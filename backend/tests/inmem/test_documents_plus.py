"""Suivi d'ouverture et échéancier des documents commerciaux."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import server
from routes.documents_plus import ScheduleIn, build_schedule, split_amount


def _make_doc(run, org, owner, **kw):
    doc = {
        "id": kw.pop("id", "d-" + owner), "org_id": org, "owner_id": owner, "doc_type": "facture",
        "status": "emis", "number": "F-2026-0001", "client_id": "e1",
        "client_snapshot": {"name": "Bar du Port", "invoice_email": "compta@bar.example"},
        "lines": [{"designation": "Fût 30L", "quantity": 2, "unit_price": 50, "tva_rate": 20,
                   "line_total_ht": 100}],
        "total_ht": 100.0, "total_ttc": 120.0, "created_at": server.now_iso(),
    }
    doc.update(kw)
    run(server.db_raw.business_documents.insert_one(dict(doc)))
    return doc


def test_split_amount_keeps_cents():
    assert split_amount(100, 3) == [33.33, 33.33, 33.34]
    assert sum(split_amount(120, 7)) == pytest.approx(120)


def test_build_schedule_validates_sum_and_order():
    today = date(2026, 11, 28)
    s = build_schedule(ScheduleIn(count=3, interval_days=30), 120, today)
    assert [i["due_date"] for i in s] == ["2026-12-28", "2027-01-27", "2027-02-26"]
    with pytest.raises(ValueError, match="somme"):
        build_schedule(ScheduleIn(installments=[{"due_date": "2026-12-01", "amount": 50}]), 120, today)
    with pytest.raises(ValueError, match="croissantes"):
        build_schedule(ScheduleIn(installments=[{"due_date": "2027-01-01", "amount": 60},
                                                {"due_date": "2026-12-01", "amount": 60}]), 120, today)


def test_share_view_and_tracking(make_client, run, monkeypatch):
    c = make_client("manager")
    doc = _make_doc(run, c.user["org_id"], c.user["id"], id="d-share")
    notified = []

    async def fake_notify(uid, org, kind, payload, **k):
        notified.append((uid, kind))
    monkeypatch.setattr(server._SUITE_DEPS, "queue_notification", fake_notify)

    r = c.post(f"/api/documents/{doc['id']}/share")
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert r.json()["url_path"] == f"/d/{token}"
    # Le même lien est réutilisé.
    assert c.post(f"/api/documents/{doc['id']}/share").json()["token"] == token

    pub = TestClient(server.app)  # visiteur anonyme
    v = pub.get(f"/api/public/documents/{token}")
    assert v.status_code == 200, v.text
    assert v.json()["number"] == "F-2026-0001" and v.json()["total_ttc"] == 120.0
    assert "owner_id" not in v.json() and "org_id" not in v.json()
    pub.get(f"/api/public/documents/{token}")
    g = pub.get(f"/api/public/documents/{token}/open.gif")
    assert g.status_code == 200 and g.headers["content-type"] == "image/gif"
    # Pixel d'un jeton inconnu : répond quand même, sans erreur.
    assert pub.get("/api/public/documents/inconnu-inconnu-inconnu/open.gif").status_code == 200
    assert pub.get("/api/public/documents/inconnu-inconnu-inconnu").status_code == 404

    t = c.get(f"/api/documents/{doc['id']}/tracking").json()
    assert t["view_count"] == 2 and t["email_open_count"] == 1
    assert t["first_viewed_at"] and t["first_email_open_at"]
    # Une seule notification par type de première ouverture.
    assert notified == [(c.user["id"], "document_viewed"), (c.user["id"], "document_viewed")]


def test_draft_cannot_be_shared_and_other_org_is_isolated(make_client, run):
    c = make_client("manager")
    draft = _make_doc(run, c.user["org_id"], c.user["id"], id="d-draft", status="brouillon", number=None)
    assert c.post(f"/api/documents/{draft['id']}/share").status_code == 422
    other = make_client("manager")
    assert other.post(f"/api/documents/{draft['id']}/share").status_code == 404
    assert other.get(f"/api/documents/{draft['id']}/tracking").status_code == 404


def test_commercial_sees_only_own_documents(make_client, run):
    m = make_client("manager")
    doc = _make_doc(run, m.user["org_id"], m.user["id"], id="d-own")
    com = make_client("commercial", org_id=m.user["org_id"])
    assert com.get(f"/api/documents/{doc['id']}/tracking").status_code == 404


def test_send_email_uses_https_link_and_pixel(make_client, run, monkeypatch):
    c = make_client("manager")
    doc = _make_doc(run, c.user["org_id"], c.user["id"], id="d-mail", doc_type="devis", number="DEV-2026-0001")
    sent = {}

    async def fake_send(*, to, subject, html, reply_to=None):
        server._assert_safe_email(subject, html)  # mêmes garde-fous que l'envoi réel
        sent.update(to=to, subject=subject, html=html)
        return "email-1"
    monkeypatch.setattr(server._SUITE_DEPS, "send_email", fake_send)
    monkeypatch.setattr(server._SUITE_DEPS, "frontend_url", lambda: "https://app.bevid.test")
    r = c.post(f"/api/documents/{doc['id']}/send-email", json={})
    assert r.status_code == 200, r.text
    assert sent["to"] == "compta@bar.example"
    assert "https://app.bevid.test/d/" in sent["html"] and "open.gif" in sent["html"]
    fresh = run(server.db_raw.business_documents.find_one({"id": doc["id"]}))
    assert fresh["status"] == "envoye" and len(fresh["sent_emails"]) == 1
    monkeypatch.setattr(server._SUITE_DEPS, "frontend_url", lambda: "http://localhost:3000")
    assert c.post(f"/api/documents/{doc['id']}/send-email", json={}).status_code == 503


def test_payment_schedule_flow(make_client, run):
    c = make_client("manager")
    draft = _make_doc(run, c.user["org_id"], c.user["id"], id="d-sched", status="brouillon", number=None)
    r = c.put(f"/api/documents/{draft['id']}/payment-schedule", json={"count": 2, "interval_days": 30})
    assert r.status_code == 200, r.text
    sched = r.json()["payment_schedule"]
    assert [i["amount"] for i in sched] == [60.0, 60.0]
    bad = c.put(f"/api/documents/{draft['id']}/payment-schedule",
                json={"installments": [{"due_date": "2027-01-01", "amount": 10}]})
    assert bad.status_code == 422

    # Échéance passée → apparaît en retard.
    past = (date.today() - timedelta(days=5)).isoformat()
    run(server.db_raw.business_documents.update_one(
        {"id": draft["id"]}, {"$set": {"status": "emis", "payment_schedule.0.due_date": past}}))
    od = c.get("/api/payments/installments?scope=overdue").json()
    assert od["count"] == 1 and od["items"][0]["days_late"] == 5
    # Facture émise : l'échéancier est figé, mais on peut marquer les règlements.
    assert c.put(f"/api/documents/{draft['id']}/payment-schedule", json={"count": 3}).status_code == 409
    for inst in sched:
        r = c.post(f"/api/documents/{draft['id']}/payment-schedule/{inst['id']}/paid", json={})
        assert r.status_code == 200
    assert r.json()["status"] == "solde"
    assert c.get("/api/payments/installments").json()["count"] == 0


def test_emit_uses_last_installment_as_due_date(make_client, run, monkeypatch):
    c = make_client("manager")
    draft = _make_doc(run, c.user["org_id"], c.user["id"], id="d-emit", status="brouillon", number=None,
                      doc_type="proforma",
                      payment_schedule=[{"id": "a", "due_date": "2027-01-10", "amount": 60, "paid_at": None},
                                        {"id": "b", "due_date": "2027-02-10", "amount": 60, "paid_at": None}])
    r = c.post(f"/api/documents/{draft['id']}/emit")
    assert r.status_code == 200, r.text
    assert r.json()["due_date"] == "2027-02-10"


def test_document_list_omits_view_log(make_client, run):
    c = make_client("manager")
    _make_doc(run, c.user["org_id"], c.user["id"], id="d-list",
              view_events=[{"at": "x", "kind": "view"}] * 50, view_count=50)
    r = c.get("/api/documents")
    assert r.status_code == 200, r.text
    row = next(d for d in r.json() if d["id"] == "d-list")
    assert "view_events" not in row and row["view_count"] == 50
