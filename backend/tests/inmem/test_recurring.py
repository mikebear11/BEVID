"""Factures récurrentes."""
from datetime import date

import server
from routes.recurring import add_months, next_occurrence


def _client(run, org, eid="e-rec"):
    run(server.db_raw.establishments.insert_one({"id": eid, "org_id": org, "name": "Hôtel Lumière",
                                                 "siren": "123456789", "email": "compta@hotel.example"}))
    return eid


def _payload(eid, **kw):
    p = {"client_id": eid, "label": "Location tireuse", "start_date": "2026-01-31",
         "lines": [{"designation": "Location tireuse 2 becs", "quantity": 1, "unit_price": 45}]}
    p.update(kw)
    return p


def test_month_arithmetic_clamps_end_of_month():
    assert add_months(date(2026, 1, 31), 1, 31) == date(2026, 2, 28)
    assert add_months(date(2026, 2, 28), 1, 31) == date(2026, 3, 31)
    assert next_occurrence(date(2026, 11, 30), "quarterly", 1, 30) == date(2027, 2, 28)
    assert next_occurrence(date(2026, 12, 15), "yearly", 1, 15) == date(2027, 12, 15)
    assert next_occurrence(date(2026, 1, 1), "weekly", 2, 1) == date(2026, 1, 15)


def test_create_validates(make_client, run):
    c = make_client()
    eid = _client(run, c.user["org_id"])
    assert c.post("/api/recurring-invoices", json=_payload("inconnu")).status_code == 404
    assert c.post("/api/recurring-invoices", json=_payload(eid, lines=[])).status_code == 422
    assert c.post("/api/recurring-invoices", json=_payload(eid, auto_send=True)).status_code == 422
    assert c.post("/api/recurring-invoices", json=_payload(eid, end_date="2025-01-01")).status_code == 422
    com = make_client("commercial", org_id=c.user["org_id"])
    assert com.post("/api/recurring-invoices", json=_payload(eid)).status_code == 403


def test_cron_catches_up_and_is_idempotent(make_client, run):
    c = make_client()
    eid = _client(run, c.user["org_id"])
    r = c.post("/api/recurring-invoices", json=_payload(eid, max_occurrences=3))
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    res = run(server._recurring_router.run_due(date(2026, 3, 1)))
    # 31/01 et 28/02 sont échues au 01/03.
    assert res == {"generated": 2, "errors": 0}
    again = run(server._recurring_router.run_due(date(2026, 3, 1)))
    assert again == {"generated": 0, "errors": 0}
    rec = c.get(f"/api/recurring-invoices/{rid}").json()
    assert rec["occurrences"] == 2 and rec["next_run_date"] == "2026-03-31"
    assert [h["period"] for h in rec["history"]] == ["2026-01-31", "2026-02-28"]
    docs = run(server.db_raw.business_documents.find({"recurring_id": rid}).to_list(10))
    assert len(docs) == 2 and all(d["status"] == "brouillon" for d in docs)
    assert docs[0]["total_ttc"] == 54.0
    # Troisième et dernière échéance, puis le modèle se désactive.
    run(server._recurring_router.run_due(date(2026, 4, 1)))
    rec = c.get(f"/api/recurring-invoices/{rid}").json()
    assert rec["occurrences"] == 3 and rec["active"] is False
    assert run(server._recurring_router.run_due(date(2026, 12, 1)))["generated"] == 0


def test_auto_emit_falls_back_to_draft_with_reason(make_client, run):
    c = make_client()
    eid = _client(run, c.user["org_id"])
    rid = c.post("/api/recurring-invoices", json=_payload(eid, auto_emit=True)).json()["id"]
    r = c.post(f"/api/recurring-invoices/{rid}/run-now")
    assert r.status_code == 200, r.text
    # Mentions légales de l'org absentes : la facture reste en brouillon, motif conservé.
    assert r.json()["status"] == "brouillon" and r.json()["error"]


def test_auto_emit_proforma_gets_number(make_client, run):
    c = make_client()
    eid = _client(run, c.user["org_id"])
    rid = c.post("/api/recurring-invoices", json=_payload(eid, doc_type="proforma", auto_emit=True)).json()["id"]
    r = c.post(f"/api/recurring-invoices/{rid}/run-now")
    assert r.status_code == 200, r.text
    assert r.json()["number"].startswith("PRO-")


def test_isolation_between_orgs(make_client, run):
    c = make_client()
    eid = _client(run, c.user["org_id"])
    rid = c.post("/api/recurring-invoices", json=_payload(eid)).json()["id"]
    other = make_client()
    assert other.get(f"/api/recurring-invoices/{rid}").status_code == 404
    assert all(x["id"] != rid for x in other.get("/api/recurring-invoices").json())


def test_cron_requires_secret(make_client):
    c = make_client()
    assert c.post("/api/cron/recurring-invoices").status_code == 401
    assert c.post("/api/cron/recurring-invoices", headers={"Authorization": "Bearer faux"}).status_code == 401
