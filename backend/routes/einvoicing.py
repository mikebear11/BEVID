"""Facturation électronique via Pennylane (API publique v2).

  - GET  /api/pennylane/config                     réglages (le jeton n'est jamais renvoyé)
  - PUT  /api/pennylane/config                     (gérant) jeton, activation, conversion Factur-X
  - POST /api/pennylane/test                       vérifie le jeton (GET /me)
  - GET  /api/pennylane/documents                  suivi des factures et avoirs émis
  - POST /api/pennylane/documents/{did}/push       envoie ou renvoie un document (gérant)
  - POST /api/pennylane/documents/{did}/refresh    relit le statut e-facture chez Pennylane
  - POST /api/cron/pennylane                       reprise des erreurs + suivi des statuts (Bearer)

Parcours d'envoi, idempotent :
  1. client Pennylane retrouvé par référence externe « bevid-<id> » ou SIREN, sinon créé ;
  2. PDF BEVID déposé (POST /file_attachments), identifiant mémorisé ;
  3. import (POST /customer_invoices/import) avec le numéro BEVID, identifiant mémorisé.
Un document qui a déjà un identifiant Pennylane n'est jamais renvoyé : Pennylane
ne dédoublonne pas lui-même. Une panne Pennylane n'empêche jamais d'émettre.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from analytics.pennylane_payload import (
    EINVOICE_FINAL, PayloadError, amounts_match, build_import_payload, customer_payload,
)

logger = logging.getLogger("bevid.pennylane")

BASE_URL = "https://app.pennylane.com/api/external/v2"
MAX_ATTEMPTS = 6
LOCK_MINUTES = 5
BACKOFF_MINUTES = (5, 15, 60, 180, 720)

# Statuts BEVID (champ pennylane_status du document)
#   non_configure · en_cours · transmise · erreur (réessai auto) · rejetee (à corriger)


class ConfigIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    convert_to_e_invoice: bool = True
    token: Optional[str] = Field(default=None, max_length=500)   # None = inchangé, "" = effacé


class PennylaneError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


def _err_text(r: httpx.Response) -> str:
    try:
        j = r.json()
        msg = j.get("message") or j.get("error") or j
        if isinstance(msg, (dict, list)):
            msg = str(msg)
    except Exception:  # noqa: BLE001
        msg = r.text
    return f"HTTP {r.status_code} : {str(msg)[:300]}"


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, set_current_org,
    render_pdf, get_org_legal, cron_secret ; optionnel pennylane_transport
    (httpx transport, pour les tests) et pennylane_sleep."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    async def _settings() -> dict:
        doc = await db.org_settings.find_one({"id": "pennylane"}, {"_id": 0}) or {}
        return {"enabled": False, "convert_to_e_invoice": True, "token": "", **(doc.get("value") or {})}

    def _public(cfg: dict) -> dict:
        tok = cfg.get("token") or ""
        return {"enabled": bool(cfg.get("enabled")), "convert_to_e_invoice": bool(cfg.get("convert_to_e_invoice")),
                "token_set": bool(tok), "token_hint": f"…{tok[-4:]}" if len(tok) >= 8 else "",
                "company_name": cfg.get("company_name") or "", "checked_at": cfg.get("checked_at")}

    def _client(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=BASE_URL, timeout=20.0,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                                 transport=getattr(deps, "pennylane_transport", None))

    async def _sleep(s: float):
        await getattr(deps, "pennylane_sleep", asyncio.sleep)(s)

    async def _call(c: httpx.AsyncClient, method: str, path: str, **kw) -> dict:
        try:
            r = await c.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise PennylaneError(f"Pennylane injoignable : {e.__class__.__name__}", retryable=True)
        if r.status_code in (200, 201):
            return r.json() if r.content else {}
        if r.status_code in (401, 403):
            raise PennylaneError("Jeton Pennylane refusé ou droits insuffisants : le jeton doit pouvoir lire et "
                                 "écrire les clients, les factures clients et les fichiers", retryable=False)
        retry = r.status_code == 409 or r.status_code == 429 or r.status_code >= 500
        raise PennylaneError(_err_text(r), retryable=retry)

    # ---------- Réglages ----------
    @router.get("/pennylane/config")
    async def get_config(user=Depends(deps.get_current_user)):
        return _public(await _settings())

    @router.put("/pennylane/config")
    async def put_config(data: ConfigIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        cur = await _settings()
        value = {**cur, "enabled": data.enabled, "convert_to_e_invoice": data.convert_to_e_invoice}
        if data.token is not None:
            value["token"] = data.token.strip()
            value.pop("company_name", None)
            value.pop("checked_at", None)
        if value["enabled"] and not value.get("token"):
            raise HTTPException(422, "Renseignez d'abord le jeton d'API Pennylane")
        await db.org_settings.update_one(
            {"id": "pennylane"},
            {"$set": {"id": "pennylane", "value": value, "org_id": user["org_id"], "updated_at": deps.now_iso()}},
            upsert=True)
        await deps.audit_log(user["id"], "pennylane_config",
                             {"enabled": data.enabled, "convert": data.convert_to_e_invoice,
                              "token_changed": data.token is not None})
        return _public(value)

    @router.post("/pennylane/test")
    async def test(user=Depends(deps.get_current_user)):
        _require_manager(user)
        cfg = await _settings()
        if not cfg.get("token"):
            raise HTTPException(422, "Aucun jeton enregistré")
        async with _client(cfg["token"]) as c:
            try:
                me = await _call(c, "GET", "/me")
            except PennylaneError as e:
                raise HTTPException(502, str(e))
        company = (me.get("company") or {}).get("name") or ""
        await db.org_settings.update_one({"id": "pennylane"}, {"$set": {
            "value.company_name": company, "value.checked_at": deps.now_iso()}})
        return {"ok": True, "company_name": company}

    # ---------- Envoi ----------
    async def _customer_id(c, doc: dict) -> int:
        cid = doc.get("client_id")
        est = (await db.establishments.find_one({"id": cid}, {"_id": 0}) if cid else None) or {}
        if est.get("pennylane_customer_id"):
            return int(est["pennylane_customer_id"])
        snap = doc.get("client_snapshot") or {}
        body = customer_payload(snap, est, cid or doc["id"])
        found = None
        filters = [[{"field": "external_reference", "operator": "eq", "value": body["external_reference"]}]]
        if body.get("reg_no"):
            filters.append([{"field": "reg_no", "operator": "eq", "value": body["reg_no"]}])
        import json as _json
        for f in filters:
            res = await _call(c, "GET", "/customers", params={"filter": _json.dumps(f), "limit": 1})
            items = res.get("items") or []
            if items:
                found = int(items[0]["id"])
                break
        if found is None:
            found = int((await _call(c, "POST", "/company_customers", json=body))["id"])
        if cid:
            await db.establishments.update_one({"id": cid}, {"$set": {"pennylane_customer_id": found}})
        return found

    async def _attachment_id(c, doc: dict, legal: dict) -> int:
        if doc.get("pennylane_file_id"):
            return int(doc["pennylane_file_id"])
        pdf = await asyncio.to_thread(deps.render_pdf, doc, legal)
        name = f"{doc.get('number') or doc['id']}.pdf".replace("/", "-")
        res = await _call(c, "POST", "/file_attachments",
                          files={"file": (name, pdf, "application/pdf")}, data={"filename": name})
        fid = int(res["id"])
        await db.business_documents.update_one({"id": doc["id"]}, {"$set": {"pennylane_file_id": fid}})
        return fid

    async def _import(c, payload: dict) -> dict:
        for attempt in range(4):
            try:
                return await _call(c, "POST", "/customer_invoices/import", json=payload)
            except PennylaneError as e:
                # 409 : fichier pas encore disponible, la doc demande de réessayer après quelques secondes.
                if "HTTP 409" in str(e) and attempt < 3:
                    await _sleep(2 + attempt * 2)
                    continue
                raise
        raise PennylaneError("Fichier jamais disponible chez Pennylane", retryable=True)

    def _next_retry(attempts: int) -> str:
        mins = BACKOFF_MINUTES[min(attempts - 1, len(BACKOFF_MINUTES) - 1)]
        return (datetime.now(timezone.utc) + timedelta(minutes=mins)).isoformat()

    async def push(doc: dict, *, force: bool = False) -> dict:
        """Envoie une facture ou un avoir émis. Ne lève jamais : renvoie le document à jour."""
        did = doc["id"]
        if doc.get("doc_type") not in ("facture", "avoir") or not doc.get("number"):
            return doc
        if doc.get("pennylane_id"):
            return doc
        if not doc.get("org_id"):
            return doc
        # Toujours lire les réglages (jeton) de l'organisation du document, même hors requête.
        deps.set_current_org(doc["org_id"])
        cfg = await _settings()
        if not cfg.get("enabled") or not cfg.get("token"):
            await db.business_documents.update_one({"id": did}, {"$set": {
                "pennylane_status": "non_configure", "pennylane_error": "Pennylane n'est pas activé pour l'organisation"}})
            return await db.business_documents.find_one({"id": did}, {"_id": 0})
        now = deps.now_iso()
        stale = (datetime.now(timezone.utc) - timedelta(minutes=LOCK_MINUTES)).isoformat()
        lock_q = {"id": did, "pennylane_id": {"$in": [None]},
                  "$or": [{"pennylane_lock_at": {"$exists": False}}, {"pennylane_lock_at": None},
                          {"pennylane_lock_at": {"$lt": stale}}]}
        claim = await db.business_documents.update_one(lock_q, {"$set": {"pennylane_lock_at": now, "pennylane_status": "en_cours"}})
        if claim.modified_count == 0:
            return await db.business_documents.find_one({"id": did}, {"_id": 0})
        attempts = int(doc.get("pennylane_attempts") or 0) + 1
        update: dict = {"pennylane_attempts": attempts, "pennylane_synced_at": now, "pennylane_lock_at": None}
        try:
            legal = await deps.get_org_legal(doc.get("org_id"))
            credited = None
            if doc["doc_type"] == "avoir" and doc.get("original_invoice_id"):
                orig = await db.business_documents.find_one({"id": doc["original_invoice_id"]}, {"_id": 0, "pennylane_id": 1})
                credited = (orig or {}).get("pennylane_id")
            async with _client(cfg["token"]) as c:
                customer = await _customer_id(c, doc)
                fresh = await db.business_documents.find_one({"id": did}, {"_id": 0})
                fid = await _attachment_id(c, fresh, legal)
                payload = build_import_payload(fresh, legal, customer_id=customer, file_attachment_id=fid,
                                               convert_to_e_invoice=bool(cfg.get("convert_to_e_invoice")),
                                               credited_invoice_id=credited)
                if not amounts_match(fresh, payload):
                    raise PayloadError(f"Total recalculé {payload['currency_amount']} € différent du PDF "
                                       f"({fresh.get('total_ttc')} €) : vérifiez les lignes")
                res = await _import(c, payload)
            ei = res.get("e_invoicing") or {}
            update.update({
                "pennylane_status": "transmise", "pennylane_id": res.get("id"), "pennylane_error": None,
                "pennylane_e_invoice": bool(payload.get("convert_to_e_invoice")),
                "pennylane_einvoice_status": ei.get("status"), "pennylane_einvoice_reason": ei.get("reason"),
                "pennylane_next_retry_at": None, "pennylane_sent_at": now,
            })
        except PayloadError as e:
            update.update({"pennylane_status": "rejetee", "pennylane_error": str(e), "pennylane_next_retry_at": None})
        except PennylaneError as e:
            retry = e.retryable and attempts < MAX_ATTEMPTS
            update.update({"pennylane_status": "erreur" if retry else "rejetee", "pennylane_error": str(e),
                           "pennylane_next_retry_at": _next_retry(attempts) if retry else None})
        except Exception as e:  # noqa: BLE001 — rendu PDF, base… : on réessaiera
            logger.exception("pennylane push %s", did)
            update.update({"pennylane_status": "erreur", "pennylane_error": f"Erreur interne : {e.__class__.__name__}",
                           "pennylane_next_retry_at": _next_retry(attempts)})
        await db.business_documents.update_one({"id": did}, {"$set": update})
        await db_raw.pennylane_log.insert_one({
            "org_id": doc.get("org_id"), "document_id": did, "number": doc.get("number"), "created_at": now,
            "status": update["pennylane_status"], "error": update.get("pennylane_error"), "attempt": attempts,
            "forced": force})
        return await db.business_documents.find_one({"id": did}, {"_id": 0})

    router.push = push

    async def refresh(doc: dict) -> dict:
        if not doc.get("org_id"):
            return doc
        deps.set_current_org(doc["org_id"])
        cfg = await _settings()
        if not doc.get("pennylane_id") or not cfg.get("token"):
            return doc
        async with _client(cfg["token"]) as c:
            res = await _call(c, "GET", f"/customer_invoices/{int(doc['pennylane_id'])}")
        ei = res.get("e_invoicing") or {}
        await db.business_documents.update_one({"id": doc["id"]}, {"$set": {
            "pennylane_einvoice_status": ei.get("status"), "pennylane_einvoice_reason": ei.get("reason"),
            "pennylane_paid": bool(res.get("paid")), "pennylane_refreshed_at": deps.now_iso()}})
        return await db.business_documents.find_one({"id": doc["id"]}, {"_id": 0})

    # ---------- Suivi ----------
    _FIELDS = {"_id": 0, "id": 1, "doc_type": 1, "number": 1, "client_snapshot.name": 1, "total_ttc": 1,
               "emitted_at": 1, "pennylane_status": 1, "pennylane_error": 1, "pennylane_id": 1,
               "pennylane_attempts": 1, "pennylane_next_retry_at": 1, "pennylane_einvoice_status": 1,
               "pennylane_einvoice_reason": 1, "pennylane_e_invoice": 1, "pennylane_sent_at": 1}

    @router.get("/pennylane/documents")
    async def documents(status: Optional[str] = None, limit: int = 100, user=Depends(deps.get_current_user)):
        base = {"doc_type": {"$in": ["facture", "avoir"]}, "number": {"$nin": [None, ""]}}
        rows = await db.business_documents.find(base, {"_id": 0, "pennylane_status": 1}).to_list(50000)
        counts: dict = {}
        for r in rows:
            k = r.get("pennylane_status") or "non_envoyee"
            counts[k] = counts.get(k, 0) + 1
        q = dict(base)
        if status == "non_envoyee":
            q["pennylane_status"] = {"$in": [None, "non_configure"]}
        elif status:
            q["pennylane_status"] = status
        items = await db.business_documents.find(q, _FIELDS).sort("emitted_at", -1).to_list(max(1, min(limit, 500)))
        return {"counts": counts, "items": items}

    async def _doc_or_404(did: str) -> dict:
        doc = await db.business_documents.find_one({"id": did}, {"_id": 0})
        if not doc or doc.get("doc_type") not in ("facture", "avoir"):
            raise HTTPException(404, "Document introuvable")
        return doc

    @router.post("/pennylane/documents/{did}/push")
    async def push_one(did: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        doc = await _doc_or_404(did)
        if not doc.get("number"):
            raise HTTPException(409, "Émettez d'abord le document")
        if doc.get("pennylane_id"):
            raise HTTPException(409, "Déjà transmis à Pennylane : un second envoi créerait un doublon")
        cfg = await _settings()
        if not cfg.get("enabled") or not cfg.get("token"):
            raise HTTPException(409, "Activez d'abord Pennylane dans les réglages")
        await db.business_documents.update_one({"id": did}, {"$set": {"pennylane_attempts": 0}})
        doc["pennylane_attempts"] = 0
        out = await push(doc, force=True)
        await deps.audit_log(user["id"], "pennylane_push", {"id": did, "status": out.get("pennylane_status")})
        return {k: out.get(k) for k in _FIELDS if k != "_id" and "." not in k}

    @router.post("/pennylane/documents/{did}/refresh")
    async def refresh_one(did: str, user=Depends(deps.get_current_user)):
        doc = await _doc_or_404(did)
        if not doc.get("pennylane_id"):
            raise HTTPException(409, "Document pas encore transmis")
        try:
            out = await refresh(doc)
        except PennylaneError as e:
            raise HTTPException(502, str(e))
        return {k: out.get(k) for k in _FIELDS if k != "_id" and "." not in k}

    # ---------- Tâche planifiée ----------
    async def run_org(org_id: str) -> dict:
        deps.set_current_org(org_id)
        cfg = await _settings()
        if not cfg.get("enabled") or not cfg.get("token"):
            return {"enabled": False}
        now = datetime.now(timezone.utc).isoformat()
        due = await db.business_documents.find(
            {"doc_type": {"$in": ["facture", "avoir"]}, "number": {"$nin": [None, ""]},
             "pennylane_id": {"$in": [None]},
             # Pas de rattrapage automatique des factures antérieures à l'activation :
             # elles sont peut-être déjà saisies dans Pennylane (doublon). Envoi manuel.
             "pennylane_status": "erreur", "pennylane_next_retry_at": {"$lte": now}},
            {"_id": 0}).sort("emitted_at", 1).to_list(200)
        # Les factures d'abord : un avoir a besoin de sa facture d'origine.
        due.sort(key=lambda d: 0 if d["doc_type"] == "facture" else 1)
        pushed = {"transmise": 0, "erreur": 0, "rejetee": 0}
        for d in due:
            st = (await push(d)).get("pennylane_status")
            if st in pushed:
                pushed[st] += 1
        refreshed = 0
        if cfg.get("convert_to_e_invoice"):
            follow = await db.business_documents.find(
                {"pennylane_id": {"$nin": [None]}, "pennylane_e_invoice": True,
                 "pennylane_einvoice_status": {"$nin": sorted(EINVOICE_FINAL)}},
                {"_id": 0}).to_list(200)
            for d in follow:
                try:
                    await refresh(d)
                    refreshed += 1
                except PennylaneError as e:
                    logger.warning("pennylane refresh %s: %s", d["id"], e)
        return {"enabled": True, "retried": len(due), **pushed, "refreshed": refreshed}

    router.run_org = run_org

    async def run_all() -> dict:
        orgs = await db_raw.org_settings.find({"id": "pennylane", "value.enabled": True}, {"_id": 0, "org_id": 1}).to_list(10000)
        out = {}
        for o in orgs:
            if o.get("org_id"):
                try:
                    out[o["org_id"]] = await run_org(o["org_id"])
                except Exception:  # noqa: BLE001
                    logger.exception("pennylane org %s", o["org_id"])
        return out

    router.run_all = run_all

    @router.post("/cron/pennylane")
    async def cron(authorization: Optional[str] = Header(None)):
        secret = deps.cron_secret()
        if not secret or not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "auth manquant")
        if not hmac.compare_digest(authorization.split(" ", 1)[1], secret):
            raise HTTPException(401, "token invalide")
        asyncio.create_task(run_all())
        return {"status": "queued"}

    return router
