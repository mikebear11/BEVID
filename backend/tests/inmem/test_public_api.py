"""API publique par clé et webhooks signés."""
import hashlib
import hmac
import json
import socket

from fastapi.testclient import TestClient

import server
from routes.public_api import is_public_https_url, sign


def _resolver(ip):
    return lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]


def test_ssrf_guard():
    assert is_public_https_url("https://hooks.example.com/x", _resolver("93.184.216.34"))
    assert not is_public_https_url("http://hooks.example.com/x", _resolver("93.184.216.34"))
    assert not is_public_https_url("https://internal/x", _resolver("10.0.0.5"))
    assert not is_public_https_url("https://x/", _resolver("127.0.0.1"))
    assert not is_public_https_url("https://x/", _resolver("169.254.169.254"))
    assert not is_public_https_url("https://user:pw@hooks.example.com/", _resolver("93.184.216.34"))


def test_api_key_lifecycle_and_v1(make_client, run):
    c = make_client()
    org = c.user["org_id"]
    for i in range(3):
        run(server.db_raw.establishments.insert_one({"id": f"e-api-{i}", "org_id": org, "name": f"Bar {i}",
                                                     "updated_at": f"2026-11-0{i + 1}T00:00:00+00:00",
                                                     "secret_note": "interne"}))
    r = c.post("/api/api-keys", json={"name": "ERP", "scopes": ["read"]})
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    assert key.startswith("bvd_") and "hash" not in r.json()
    assert all("key" not in k and "hash" not in k for k in c.get("/api/api-keys").json())

    api = TestClient(server.app)
    assert api.get("/api/v1/establishments").status_code == 401
    assert api.get("/api/v1/establishments", headers={"X-API-Key": "bvd_faux"}).status_code == 401
    h = {"Authorization": f"Bearer {key}"}
    p1 = api.get("/api/v1/establishments?limit=2", headers=h).json()
    assert [e["id"] for e in p1["data"]] == ["e-api-0", "e-api-1"] and p1["next"] == "e-api-1"
    assert "secret_note" not in p1["data"][0]
    p2 = api.get(f"/api/v1/establishments?limit=2&after={p1['next']}", headers=h).json()
    assert [e["id"] for e in p2["data"]] == ["e-api-2"] and p2["next"] is None
    since = api.get("/api/v1/establishments?updated_since=2026-11-02", headers=h).json()
    assert len(since["data"]) == 2
    # Lecture seule : écriture refusée.
    assert api.post("/api/v1/establishments", json={"name": "X"}, headers=h).status_code == 403
    # Une clé ne donne pas accès aux routes de l'application.
    assert api.get("/api/api-keys", headers=h).status_code == 401
    # Isolation : une autre org ne voit rien de celle-ci.
    other = make_client()
    k2 = other.post("/api/api-keys", json={"name": "B"}).json()["key"]
    assert api.get("/api/v1/establishments", headers={"X-API-Key": k2}).json()["data"] == []
    assert api.get("/api/v1/establishments/e-api-0", headers={"X-API-Key": k2}).status_code == 404
    # Révocation immédiate.
    kid = r.json()["id"]
    assert c.delete(f"/api/api-keys/{kid}").status_code == 200
    assert api.get("/api/v1/establishments", headers=h).status_code == 401


def test_write_scope_idempotent_and_webhook_signed(make_client, run, monkeypatch):
    c = make_client()
    monkeypatch.setattr(server._SUITE_DEPS, "resolver", _resolver("93.184.216.34"), raising=False)
    calls = []

    async def fake_post(url, body, headers):
        calls.append((url, body, headers))
        return 200
    monkeypatch.setattr(server._SUITE_DEPS, "http_post", fake_post, raising=False)

    assert c.post("/api/webhooks", json={"url": "http://x.example/h", "events": ["order.created"]}).status_code == 422
    assert c.post("/api/webhooks", json={"url": "https://x.example/h", "events": ["nope"]}).status_code == 422
    hook = c.post("/api/webhooks", json={"url": "https://hooks.example.com/bevid",
                                         "events": ["establishment.created"]}).json()
    assert hook["secret"].startswith("whsec_")
    assert c.get("/api/webhooks").json()[0]["secret"].endswith("…")

    key = c.post("/api/api-keys", json={"name": "ERP", "scopes": ["read", "write"]}).json()["key"]
    api = TestClient(server.app)
    h = {"X-API-Key": key}
    r = api.post("/api/v1/establishments", json={"name": "Brasserie API", "external_id": "erp-42"}, headers=h)
    assert r.status_code == 200, r.text
    again = api.post("/api/v1/establishments", json={"name": "Doublon", "external_id": "erp-42"}, headers=h)
    assert again.json()["id"] == r.json()["id"]

    # Livraison synchrone pour vérifier la signature.
    run(server._public_api_router.emit_event(c.user["org_id"], "establishment.created", {"id": "x"}, wait=True))
    url, body, headers = calls[-1]
    expected = "sha256=" + hmac.new(hook["secret"].encode(), headers["X-Bevid-Timestamp"].encode() + b"." + body,
                                    hashlib.sha256).hexdigest()
    assert headers["X-Bevid-Signature"] == expected == sign(hook["secret"], headers["X-Bevid-Timestamp"], body)
    assert json.loads(body)["event"] == "establishment.created"
    t = c.post(f"/api/webhooks/{hook['id']}/test")
    assert t.json()["ok"] is True
    deliveries = c.get(f"/api/webhooks/{hook['id']}/deliveries").json()
    assert any(d["status"] == "delivered" for d in deliveries)


def test_webhook_retries_then_fails_and_rechecks_dns(make_client, run, monkeypatch):
    c = make_client()
    monkeypatch.setattr(server._SUITE_DEPS, "resolver", _resolver("93.184.216.34"), raising=False)
    hook = c.post("/api/webhooks", json={"url": "https://hooks.example.com/bevid", "events": ["order.created"]}).json()
    attempts = []

    async def failing(url, body, headers):
        attempts.append(1)
        return 500
    monkeypatch.setattr(server._SUITE_DEPS, "http_post", failing, raising=False)
    ok = run(server._public_api_router.deliver(hook, "order.created", {}, "d-retry", delays=(0, 0)))
    assert ok is False and len(attempts) == 3
    # L'adresse devient privée : aucun envoi.
    monkeypatch.setattr(server._SUITE_DEPS, "resolver", _resolver("10.1.2.3"), raising=False)
    ok = run(server._public_api_router.deliver(hook, "order.created", {}, "d-dns", delays=(0, 0)))
    assert ok is False and len(attempts) == 3
