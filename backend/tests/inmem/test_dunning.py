"""Relances sur échéance : configuration, envoi idempotent, pause, lien de paiement."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import server


def _ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _seed(run, org):
    run(server.db_raw.establishments.insert_one({"id": "de1", "org_id": org, "name": "Bar Quai", "email": "quai@bar.example",
                                                 "payment_terms_days": 30}))
    run(server.db_raw.establishments.insert_one({"id": "de2", "org_id": org, "name": "Bar Sans Mail"}))
    run(server.db_raw.orders.insert_one({"id": "do1", "org_id": org, "client_id": "de1", "client_name": "Bar Quai",
                                         "total": 240.0, "payment_status": "unpaid", "status": "livre", "created_at": _ago(40)}))
    run(server.db_raw.orders.insert_one({"id": "do2", "org_id": org, "client_id": "de2", "client_name": "Bar Sans Mail",
                                         "total": 50.0, "payment_status": "unpaid", "status": "livre", "created_at": _ago(40)}))
    run(server.db_raw.orders.insert_one({"id": "do3", "org_id": org, "client_id": "de1", "total": 70.0,
                                         "payment_status": "paid", "created_at": _ago(40)}))


def test_dunning_flow(make_client, run, monkeypatch):
    c = make_client()
    org = c.user["org_id"]
    _seed(run, org)
    sent = []

    async def fake_send(*, to, subject, html, reply_to=None):
        server._assert_safe_email(subject, html)
        sent.append((to, subject, html))
        return "id"
    monkeypatch.setattr(server._SUITE_DEPS, "send_email", fake_send)
    monkeypatch.setattr(server._SUITE_DEPS, "frontend_url", lambda: "https://app.bevid.test")
    monkeypatch.setattr(server._SUITE_DEPS, "pay_enabled", lambda: True)

    cfg = c.get("/api/dunning/config").json()
    assert cfg["enabled"] is False and len(cfg["steps"]) == 4
    assert c.post("/api/dunning/run-now").status_code == 409            # désactivé
    cfg["enabled"] = True
    r = c.put("/api/dunning/config", json=cfg)
    assert r.status_code == 200, r.text

    pv = c.get("/api/dunning/preview").json()                           # échue depuis 10 j → J+7
    assert pv["count"] == 2
    row = next(i for i in pv["items"] if i["order_id"] == "do1")
    assert row["offset_days"] == 7 and row["to"] == "quai@bar.example" and "240,00 €" in row["text"]

    res = c.post("/api/dunning/run-now").json()
    assert res == {"enabled": True, "planned": 2, "sent": 1, "failed": 0, "skipped": 1, "duplicate": 0}
    assert len(sent) == 1 and "/api/public/orders/pay/" in sent[0][2]
    # Deuxième passage le même jour : rien ne repart.
    assert c.post("/api/dunning/run-now").json()["sent"] == 0 and len(sent) == 1
    hist = c.get("/api/dunning/history").json()
    assert {h["status"] for h in hist} >= {"sent", "skipped"}

    # Un échec d'envoi libère l'étape.
    run(server.db_raw.orders.update_one({"id": "do1"}, {"$unset": {"dunning": ""}}))

    async def boom(**k):
        raise RuntimeError("smtp down")
    monkeypatch.setattr(server._SUITE_DEPS, "send_email", boom)
    assert c.post("/api/dunning/run-now").json()["failed"] == 1
    assert "dunning" not in run(server.db_raw.orders.find_one({"id": "do1"})) or \
        not run(server.db_raw.orders.find_one({"id": "do1"}))["dunning"].get("sent")

    # Pause du client.
    monkeypatch.setattr(server._SUITE_DEPS, "send_email", fake_send)
    assert c.put("/api/dunning/pause/de1", json={"paused": True}).status_code == 200
    assert c.get("/api/dunning/preview").json()["count"] == 1


def test_dunning_config_validation_and_rbac(make_client):
    c = make_client()
    bad = {"enabled": True, "channel": "email", "steps": [{"offset_days": 5, "body": "a"}, {"offset_days": 5, "body": "b"}]}
    assert c.put("/api/dunning/config", json=bad).status_code == 422
    rep = make_client("commercial", org_id=c.user["org_id"])
    assert rep.put("/api/dunning/config", json={"steps": [{"offset_days": 1, "body": "x"}]}).status_code == 403


def test_public_pay_link(make_client, run, monkeypatch):
    c = make_client()
    org = c.user["org_id"]
    _seed(run, org)
    tok = server._dunning_router.pay_token(org, "do1")
    pub = TestClient(server.app)
    assert pub.get("/api/public/orders/pay/" + tok[:-2] + "xx").status_code == 404
    calls = []

    async def fake_checkout(order, origin):
        calls.append(order["id"])
        return "https://checkout.stripe.com/c/pay/test"
    monkeypatch.setattr(server._SUITE_DEPS, "order_checkout", fake_checkout)
    r = pub.get("/api/public/orders/pay/" + tok, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://checkout.stripe.com/")
    paid = server._dunning_router.pay_token(org, "do3")
    assert "déjà réglée" in pub.get("/api/public/orders/pay/" + paid).text and calls == ["do1"]


def test_cron_requires_secret(make_client):
    pub = TestClient(server.app)
    assert pub.post("/api/cron/dunning").status_code == 401
    assert pub.post("/api/cron/dunning", headers={"Authorization": "Bearer nope"}).status_code == 401
