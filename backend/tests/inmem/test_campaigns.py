"""Campagnes e-mail et SMS, consentement et désinscription."""
from fastapi.testclient import TestClient

import server
from routes.campaigns import recipient_for, render


def _ests(run, org):
    rows = [
        {"id": "e-ok", "name": "Bar Alpha", "city": "Lyon", "type": "bar", "email": "alpha@bar.example",
         "phone": "06 12 34 56 78", "marketing": {"email_opt_in": True, "sms_opt_in": True}},
        {"id": "e-noconsent", "name": "Bar Beta", "city": "Lyon", "type": "bar", "email": "beta@bar.example"},
        {"id": "e-nomail", "name": "Bar Gamma", "city": "Lyon", "type": "bar",
         "marketing": {"email_opt_in": True}},
        {"id": "e-paris", "name": "Cave Delta", "city": "Paris", "type": "caviste", "email": "d@cave.example",
         "marketing": {"email_opt_in": True}},
    ]
    for r in rows:
        run(server.db_raw.establishments.insert_one({**r, "org_id": org}))


def test_helpers():
    assert render("Bonjour {{ nom }} à {{ville}}", {"name": "Bar", "city": "Lyon"}) == "Bonjour Bar à Lyon"
    assert recipient_for({"phone": "06 12 34 56 78"}, "sms") == "+33612345678"
    assert recipient_for({"contacts": [{"email": "x@y.fr"}]}, "email") == "x@y.fr"
    assert recipient_for({"phone": "12"}, "sms") is None


def test_campaign_respects_consent_and_is_idempotent(make_client, run, monkeypatch):
    c = make_client()
    org = c.user["org_id"]
    _ests(run, org)
    sent = []

    async def fake_send(*, to, subject, html, reply_to=None):
        server._assert_safe_email(subject, html)
        sent.append((to, subject, html))
        return "id"
    monkeypatch.setattr(server._SUITE_DEPS, "send_email", fake_send)
    monkeypatch.setattr(server._SUITE_DEPS, "frontend_url", lambda: "https://app.bevid.test")

    assert c.post("/api/campaigns", json={"name": "x", "channel": "email", "body": "b"}).status_code == 422
    r = c.post("/api/campaigns", json={"name": "Bières de Noël", "channel": "email",
                                       "subject": "Nouveautés pour {{nom}}",
                                       "body": "Bonjour {{nom}},\n\nNos bières de Noël arrivent.",
                                       "audience": {"cities": ["Lyon"]}})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    aud = c.post(f"/api/campaigns/{cid}/audience").json()
    assert aud == {**aud, "matching": 3, "with_consent": 2, "reachable": 1}

    stats = run(server._campaigns_router.deliver(cid))
    assert stats["sent"] == 1 and stats["skipped"] == 1 and stats["targeted"] == 2
    assert sent[0][0] == "alpha@bar.example" and sent[0][1] == "Nouveautés pour Bar Alpha"
    assert "/unsubscribe/" in sent[0][2] and "open/" in sent[0][2]
    # Relancer ne renvoie rien.
    assert run(server._campaigns_router.deliver(cid)) == {"status": "ignored"}
    assert len(sent) == 1

    msgs = c.get(f"/api/campaigns/{cid}/messages").json()
    mid = msgs["items"][0]["id"]
    pub = TestClient(server.app)
    assert pub.get(f"/api/public/campaigns/open/{mid}.gif").status_code == 200
    assert c.get(f"/api/campaigns/{cid}/messages").json()["opened"] == 1
    assert c.patch(f"/api/campaigns/{cid}", json={"body": "changé"}).status_code == 409


def test_unsubscribe_link(make_client, run):
    c = make_client()
    org = c.user["org_id"]
    _ests(run, org)
    token = server._campaigns_router.unsubscribe_token(org, "e-ok", "email")
    pub = TestClient(server.app)
    assert pub.get(f"/api/public/unsubscribe/{token}").json()["subscribed"] is True
    assert pub.post(f"/api/public/unsubscribe/{token}").status_code == 200
    est = run(server.db_raw.establishments.find_one({"id": "e-ok", "org_id": org}))
    assert est["marketing"]["email_opt_in"] is False and est["marketing"]["sms_opt_in"] is True
    forged = token[:-4] + "0000"
    assert pub.post(f"/api/public/unsubscribe/{forged}").status_code == 404


def test_consent_update_and_sms(make_client, run, monkeypatch):
    c = make_client()
    org = c.user["org_id"]
    _ests(run, org)
    r = c.put("/api/marketing/consent/e-noconsent", json={"sms_opt_in": True, "source": "formulaire salon"})
    assert r.status_code == 200 and r.json()["sms_opt_in"] is True
    texts = []

    async def fake_sms(to, body):
        texts.append((to, body))
        return {"ok": True}
    monkeypatch.setattr(server._SUITE_DEPS, "send_sms", fake_sms)
    monkeypatch.setattr(server._SUITE_DEPS, "frontend_url", lambda: "https://app.bevid.test")
    run(server.db_raw.establishments.update_one({"id": "e-noconsent", "org_id": org}, {"$set": {"phone": "0700000000"}}))
    cid = c.post("/api/campaigns", json={"name": "Promo", "channel": "sms", "body": "-10 % chez {{nom}}"}).json()["id"]
    stats = run(server._campaigns_router.deliver(cid))
    assert stats["sent"] == 2
    assert all("Désinscription" in t for _, t in texts)
    assert c.post("/api/campaigns", json={"name": "Long", "channel": "sms", "body": "x" * 500}).status_code == 422


def test_scheduling_and_permissions(make_client, run):
    c = make_client()
    cid = c.post("/api/campaigns", json={"name": "Plus tard", "channel": "email", "subject": "s",
                                         "body": "b"}).json()["id"]
    assert c.post(f"/api/campaigns/{cid}/send?scheduled_at=2020-01-01T10:00:00Z").status_code == 422
    r = c.post(f"/api/campaigns/{cid}/send?scheduled_at=2999-01-01T10:00:00Z")
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    assert run(server._campaigns_router.run_scheduled()) == 0
    com = make_client("commercial", org_id=c.user["org_id"])
    assert com.get("/api/campaigns").status_code == 403
    other = make_client()
    assert other.get(f"/api/campaigns/{cid}").status_code == 404
