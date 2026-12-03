"""Pennylane v2 : réglages, envoi idempotent, reprise, avoir, suivi e-facture (API simulée)."""
import json

import httpx

import server


class FakePennylane:
    def __init__(self):
        self.calls = []
        self.invoices = {}
        self.attach_409 = 1          # premier import : fichier pas encore prêt
        self.fail_import = None      # code HTTP à renvoyer à l'import
        self.customers = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.replace("/api/external/v2", "")
        self.calls.append((req.method, path))
        assert req.headers["authorization"] == "Bearer tok-12345678"
        if path == "/me":
            return httpx.Response(200, json={"company": {"name": "Brasserie Test"}})
        if path == "/customers":
            f = json.loads(req.url.params["filter"])[0]
            hits = [c for c in self.customers if c.get(f["field"]) == f["value"]]
            return httpx.Response(200, json={"items": hits[:1], "has_more": False, "next_cursor": None})
        if path == "/company_customers":
            body = json.loads(req.content)
            c = {"id": 500 + len(self.customers), **body}
            self.customers.append(c)
            return httpx.Response(201, json={"id": c["id"]})
        if path == "/file_attachments":
            assert b"%PDF" in req.content
            return httpx.Response(201, json={"id": 900 + len(self.calls)})
        if path == "/customer_invoices/import":
            if self.fail_import:
                return httpx.Response(self.fail_import, json={"message": "boom"})
            if self.attach_409:
                self.attach_409 -= 1
                return httpx.Response(409, json={"message": "file not ready"})
            body = json.loads(req.content)
            iid = 7000 + len(self.invoices)
            self.invoices[iid] = body
            return httpx.Response(201, json={"id": iid, "e_invoicing": {"status": "submitted"}})
        if path.startswith("/customer_invoices/"):
            return httpx.Response(200, json={"id": int(path.rsplit("/", 1)[1]), "paid": False,
                                             "e_invoicing": {"status": "accepted", "reason": None}})
        return httpx.Response(404, json={"message": "?"})


def _setup(make_client, run, monkeypatch):
    c = make_client("manager")
    org = c.user["org_id"]
    fake = FakePennylane()
    monkeypatch.setattr(server._SUITE_DEPS, "pennylane_transport", httpx.MockTransport(fake.handler), raising=False)

    async def no_sleep(s):
        return None
    monkeypatch.setattr(server._SUITE_DEPS, "pennylane_sleep", no_sleep, raising=False)
    monkeypatch.setattr(server._SUITE_DEPS, "render_pdf", lambda doc, legal: b"%PDF-1.7 fake")
    ids = {k: f"{k}-{org}" for k in ("pe1", "pf1", "pa1", "pf2")}
    run(server.db_raw.establishments.insert_one({"id": ids["pe1"], "org_id": org, "name": "Bar du Port", "address": "2 quai Nord",
                                                 "postal_code": "13002", "city": "Marseille", "siren": "123456789"}))
    base = {"org_id": org, "owner_id": c.user["id"], "status": "emis", "client_id": ids["pe1"],
            "client_snapshot": {"name": "Bar du Port", "postal_code": "13002", "city": "Marseille", "siren": "123456789"},
            "lines": [{"designation": "Fût 30L", "quantity": 2, "unit_price": 50, "tva_rate": 20, "line_total_ht": 100}],
            "total_ht": 100.0, "total_ttc": 120.0, "emitted_at": "2026-12-03T09:00:00+00:00", "due_date": "2027-01-02"}
    run(server.db_raw.business_documents.insert_one({**base, "id": ids["pf1"], "doc_type": "facture", "number": "F-2026-0001"}))
    run(server.db_raw.business_documents.insert_one({**base, "id": ids["pa1"], "doc_type": "avoir", "number": "A-2026-0001",
                                                     "original_invoice_id": ids["pf1"], "reason": "casse"}))
    return c, org, fake, ids


def test_config_hides_token_and_rbac(make_client, run, monkeypatch):
    c, org, fake, ids = _setup(make_client, run, monkeypatch)
    assert c.put("/api/pennylane/config", json={"enabled": True}).status_code == 422      # pas de jeton
    r = c.put("/api/pennylane/config", json={"enabled": True, "convert_to_e_invoice": True, "token": "tok-12345678"})
    assert r.status_code == 200 and r.json()["token_set"] and "token" not in r.json() and r.json()["token_hint"] == "…5678"
    assert "tok-12345678" not in c.get("/api/pennylane/config").text
    assert c.post("/api/pennylane/test").json() == {"ok": True, "company_name": "Brasserie Test"}
    rep = make_client("commercial", org_id=org)
    assert rep.put("/api/pennylane/config", json={"enabled": False}).status_code == 403
    assert rep.post(f"/api/pennylane/documents/{ids['pf1']}/push").status_code == 403
    # Le jeton reste inchangé si on ne le renvoie pas.
    assert c.put("/api/pennylane/config", json={"enabled": True, "convert_to_e_invoice": False}).json()["token_set"]


def test_push_flow_idempotent_credit_note_and_cron(make_client, run, monkeypatch):
    c, org, fake, ids = _setup(make_client, run, monkeypatch)
    # Non activé : l'avoir est marqué, rien ne part.
    out = run(server._einvoicing_router.push(run(server.db_raw.business_documents.find_one({"id": ids["pf1"]}, {"_id": 0}))))
    assert out["pennylane_status"] == "non_configure" and fake.calls == []
    c.put("/api/pennylane/config", json={"enabled": True, "convert_to_e_invoice": True, "token": "tok-12345678"})

    # Avoir avant sa facture : rejeté proprement, à corriger.
    r = c.post(f"/api/pennylane/documents/{ids['pa1']}/push").json()
    assert r["pennylane_status"] == "rejetee" and "facture d'origine" in r["pennylane_error"]

    # Facture : client créé, PDF déposé, 409 puis import réussi.
    r = c.post(f"/api/pennylane/documents/{ids['pf1']}/push").json()
    assert r["pennylane_status"] == "transmise", r
    assert r["pennylane_id"] == 7000 and r["pennylane_einvoice_status"] == "submitted"
    sent = fake.invoices[7000]
    assert sent["invoice_number"] == "F-2026-0001" and sent["currency_amount"] == "120.00"
    assert sent["convert_to_e_invoice"] is True and set(sent["legal_notices"]) == {
        "late_payment_penalties", "fixed_recovery_cost", "discount_terms"}
    assert run(server.db_raw.establishments.find_one({"id": ids["pe1"]}))["pennylane_customer_id"] >= 500
    # Second envoi refusé : pas de doublon.
    assert c.post(f"/api/pennylane/documents/{ids['pf1']}/push").status_code == 409
    n_imports = sum(1 for m, p in fake.calls if p == "/customer_invoices/import")

    # L'avoir repasse : client en cache (pas de nouvelle création), montants négatifs, lien vers la facture.
    r = c.post(f"/api/pennylane/documents/{ids['pa1']}/push").json()
    assert r["pennylane_status"] == "transmise"
    credit = fake.invoices[r["pennylane_id"]]
    assert credit["credited_invoice_id"] == 7000 and credit["currency_amount"] == "-120.00"
    assert sum(1 for m, p in fake.calls if p == "/company_customers") == 1
    assert sum(1 for m, p in fake.calls if p == "/customer_invoices/import") == n_imports + 1

    # Suivi : compteurs, actualisation du statut e-facture.
    lst = c.get("/api/pennylane/documents").json()
    assert lst["counts"] == {"transmise": 2}
    assert c.post(f"/api/pennylane/documents/{ids['pf1']}/refresh").json()["pennylane_einvoice_status"] == "accepted"

    # Cron : actualise l'avoir encore « submitted ».
    res = run(server._einvoicing_router.run_org(org))
    assert res["enabled"] is True and res["refreshed"] == 1


def test_errors_retry_then_reject(make_client, run, monkeypatch):
    c, org, fake, ids = _setup(make_client, run, monkeypatch)
    c.put("/api/pennylane/config", json={"enabled": True, "convert_to_e_invoice": False, "token": "tok-12345678"})
    fake.fail_import = 503
    r = c.post(f"/api/pennylane/documents/{ids['pf1']}/push").json()
    assert r["pennylane_status"] == "erreur" and r["pennylane_next_retry_at"] and "503" in r["pennylane_error"]
    file_id = run(server.db_raw.business_documents.find_one({"id": ids["pf1"]}))["pennylane_file_id"]
    # Reprise par la tâche planifiée une fois l'échéance passée : le PDF déjà déposé est réutilisé.
    run(server.db_raw.business_documents.update_one({"id": ids["pf1"]}, {"$set": {"pennylane_next_retry_at": "2000-01-01"}}))
    fake.fail_import = None
    fake.attach_409 = 0
    res = run(server._einvoicing_router.run_org(org))
    assert res["transmise"] >= 1
    doc = run(server.db_raw.business_documents.find_one({"id": ids["pf1"]}))
    assert doc["pennylane_status"] == "transmise" and doc["pennylane_file_id"] == file_id
    # Erreur de validation (422) : rejetée, pas de réessai automatique.
    fake.fail_import = 422
    run(server.db_raw.business_documents.insert_one({**{k: v for k, v in doc.items() if not k.startswith("pennylane") and k != "_id"},
                                                     "id": ids["pf2"], "number": "F-2026-0002"}))
    r = c.post(f"/api/pennylane/documents/{ids['pf2']}/push").json()
    assert r["pennylane_status"] == "rejetee" and r["pennylane_next_retry_at"] is None
    assert c.get("/api/pennylane/documents", params={"status": "rejetee"}).json()["items"][0]["id"] == ids["pf2"]


def test_cron_requires_secret(make_client):
    from fastapi.testclient import TestClient
    assert TestClient(server.app).post("/api/cron/pennylane").status_code == 401
