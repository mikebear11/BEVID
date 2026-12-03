"""Factures récurrentes (abonnements, location de matériel, contrats de fourniture).

Un modèle récurrent génère à chaque échéance un document (facture ou proforma)
à partir de ses lignes. Selon le réglage, le document reste en brouillon pour
relecture, ou il est émis (numéro attribué), puis éventuellement envoyé par
e-mail avec son lien de suivi.

  - GET    /api/recurring-invoices
  - POST   /api/recurring-invoices
  - PATCH  /api/recurring-invoices/{rid}
  - DELETE /api/recurring-invoices/{rid}          (désactive, garde l'historique)
  - POST   /api/recurring-invoices/{rid}/run-now
  - POST   /api/cron/recurring-invoices           (Bearer WEBHOOK_CRON_SECRET)

Idempotence : chaque échéance est « réservée » par une mise à jour atomique
conditionnée à `next_run_date`. Deux crons simultanés ne génèrent jamais deux
fois la même échéance.
"""

from __future__ import annotations

import asyncio
import calendar
import hmac
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("bevid.recurring")

Frequency = Literal["weekly", "monthly", "quarterly", "yearly"]
_HISTORY_MAX = 60


def add_months(d: date, months: int, anchor_day: int) -> date:
    """Ajoute des mois en gardant le jour d'ancrage, borné à la fin du mois."""
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(anchor_day, calendar.monthrange(y, m)[1]))


def next_occurrence(current: date, frequency: str, interval: int, anchor_day: int) -> date:
    if frequency == "weekly":
        return current + timedelta(weeks=interval)
    months = {"monthly": 1, "quarterly": 3, "yearly": 12}[frequency] * interval
    return add_months(current, months, anchor_day)


class RecurringLine(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product_id: Optional[str] = None
    sku: Optional[str] = ""
    designation: str
    format: Optional[str] = ""
    quantity: float = Field(default=1.0, gt=0)
    unit: Optional[str] = ""
    unit_price: float = Field(default=0.0, ge=0)
    discount_pct: float = Field(default=0.0, ge=0, le=100)
    tva_rate: float = 20.0
    is_deposit: bool = False
    is_service: bool = True   # par défaut : location, maintenance, abonnement


class RecurringIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    client_id: str
    label: str = Field(min_length=1, max_length=120)
    doc_type: Literal["facture", "proforma"] = "facture"
    lines: List[RecurringLine] = Field(min_length=1)
    notes: Optional[str] = ""
    frequency: Frequency = "monthly"
    interval: int = Field(default=1, ge=1, le=12)
    start_date: str
    end_date: Optional[str] = None
    max_occurrences: Optional[int] = Field(default=None, ge=1, le=600)
    auto_emit: bool = False
    auto_send: bool = False


class RecurringPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: Optional[str] = None
    lines: Optional[List[RecurringLine]] = None
    notes: Optional[str] = None
    frequency: Optional[Frequency] = None
    interval: Optional[int] = Field(default=None, ge=1, le=12)
    end_date: Optional[str] = None
    max_occurrences: Optional[int] = Field(default=None, ge=1, le=600)
    auto_emit: Optional[bool] = None
    auto_send: Optional[bool] = None
    active: Optional[bool] = None


def _parse(d: Optional[str], field: str) -> Optional[date]:
    if not d:
        return None
    try:
        return date.fromisoformat(d[:10])
    except ValueError:
        raise HTTPException(422, f"{field} invalide")


def _is_finished(r: dict) -> bool:
    if r.get("max_occurrences") and r.get("occurrences", 0) >= r["max_occurrences"]:
        return True
    end = r.get("end_date")
    return bool(end and r.get("next_run_date") and r["next_run_date"] > end)


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, set_current_org,
    create_document, document_create_model, emit_document, cron_secret,
    send_document_email (optionnel)."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    async def _generate(r: dict, run_date: str, actor: dict) -> dict:
        """Crée (et éventuellement émet/envoie) le document d'une échéance."""
        payload = deps.document_create_model(
            doc_type=r["doc_type"], client_id=r["client_id"], lines=r["lines"],
            notes="\n".join(filter(None, [r.get("notes"), f"Échéance du {run_date}"])),
        )
        doc = await deps.create_document(payload, actor)
        await db.business_documents.update_one(
            {"id": doc["id"]}, {"$set": {"recurring_id": r["id"], "recurring_period": run_date}}
        )
        result = {"document_id": doc["id"], "status": "brouillon", "at": deps.now_iso(), "period": run_date}
        if r.get("auto_emit"):
            try:
                emitted = await deps.emit_document(doc["id"], actor)
                result.update(status=emitted.get("status"), number=emitted.get("number"))
            except HTTPException as e:
                # Facture invalide (mentions, SIREN…) : reste en brouillon, motif tracé.
                result.update(status="brouillon", error=str(e.detail)[:300])
        if r.get("auto_send") and result.get("number") and getattr(deps, "send_document_email", None):
            try:
                await deps.send_document_email(doc["id"], actor)
                result["sent"] = True
            except HTTPException as e:
                result["send_error"] = str(e.detail)[:300]
        return result

    async def _claim_and_run(r: dict, actor: dict, today: date, force: bool = False) -> Optional[dict]:
        """Réserve l'échéance courante puis génère. Retourne le résultat ou None."""
        run_date = r["next_run_date"]
        if not force and run_date > today.isoformat():
            return None
        if _is_finished(r):
            await db_raw.recurring_invoices.update_one({"id": r["id"]}, {"$set": {"active": False}})
            return None
        nxt = next_occurrence(date.fromisoformat(run_date), r["frequency"], r.get("interval", 1),
                              r.get("anchor_day") or date.fromisoformat(r["start_date"]).day)
        claimed = await db_raw.recurring_invoices.update_one(
            {"id": r["id"], "next_run_date": run_date, "active": True},
            {"$set": {"next_run_date": nxt.isoformat(), "updated_at": deps.now_iso()},
             "$inc": {"occurrences": 1}},
        )
        if claimed.modified_count == 0:
            return None  # déjà traité par un autre passage
        deps.set_current_org(r["org_id"])
        try:
            result = await _generate(r, run_date, actor)
        except Exception as e:  # rendre l'échéance rejouable
            logger.exception("recurring %s: génération échouée", r["id"])
            await db_raw.recurring_invoices.update_one(
                {"id": r["id"], "next_run_date": nxt.isoformat()},
                {"$set": {"next_run_date": run_date, "last_error": str(e)[:300]}, "$inc": {"occurrences": -1}},
            )
            return {"failed": True, "error": str(e)[:300], "period": run_date}
        upd = {"$set": {"last_document_id": result["document_id"], "last_run_at": result["at"],
                        "last_error": result.get("error")},
               "$push": {"history": {"$each": [result], "$slice": -_HISTORY_MAX}}}
        fresh = {**r, "next_run_date": nxt.isoformat(), "occurrences": r.get("occurrences", 0) + 1}
        if _is_finished(fresh):
            upd["$set"]["active"] = False
        await db_raw.recurring_invoices.update_one({"id": r["id"]}, upd)
        return result

    @router.get("/recurring-invoices")
    async def list_recurring(user=Depends(deps.get_current_user)):
        _require_manager(user)
        items = await db.recurring_invoices.find({}, {"_id": 0, "history": 0}).sort("next_run_date", 1).to_list(1000)
        return items

    @router.get("/recurring-invoices/{rid}")
    async def get_recurring(rid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        r = await db.recurring_invoices.find_one({"id": rid}, {"_id": 0})
        if not r:
            raise HTTPException(404, "Modèle introuvable")
        return r

    @router.post("/recurring-invoices")
    async def create_recurring(data: RecurringIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        start = _parse(data.start_date, "Date de début")
        end = _parse(data.end_date, "Date de fin")
        if end and end < start:
            raise HTTPException(422, "La date de fin précède la date de début")
        if not await db.establishments.find_one({"id": data.client_id}, {"_id": 0, "id": 1}):
            raise HTTPException(404, "Client introuvable")
        if data.auto_send and not data.auto_emit:
            raise HTTPException(422, "L'envoi automatique nécessite l'émission automatique")
        doc = {
            "id": str(uuid.uuid4()), "org_id": user["org_id"], "owner_id": user["id"],
            **data.model_dump(mode="json"),
            "anchor_day": start.day, "next_run_date": start.isoformat(),
            "occurrences": 0, "active": True, "history": [],
            "created_at": deps.now_iso(), "updated_at": deps.now_iso(),
        }
        await db.recurring_invoices.insert_one(dict(doc))
        await deps.audit_log(user["id"], "recurring_create", {"id": doc["id"]})
        doc.pop("_id", None)
        return doc

    @router.patch("/recurring-invoices/{rid}")
    async def update_recurring(rid: str, data: RecurringPatch, user=Depends(deps.get_current_user)):
        _require_manager(user)
        r = await db.recurring_invoices.find_one({"id": rid}, {"_id": 0})
        if not r:
            raise HTTPException(404, "Modèle introuvable")
        upd = {k: v for k, v in data.model_dump(mode="json", exclude_unset=True).items()}
        if "end_date" in upd and upd["end_date"]:
            _parse(upd["end_date"], "Date de fin")
        merged = {**r, **upd}
        if merged.get("auto_send") and not merged.get("auto_emit"):
            raise HTTPException(422, "L'envoi automatique nécessite l'émission automatique")
        upd["updated_at"] = deps.now_iso()
        await db.recurring_invoices.update_one({"id": rid}, {"$set": upd})
        return await db.recurring_invoices.find_one({"id": rid}, {"_id": 0, "history": 0})

    @router.delete("/recurring-invoices/{rid}")
    async def deactivate_recurring(rid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        res = await db.recurring_invoices.update_one({"id": rid}, {"$set": {"active": False}})
        if res.matched_count == 0:
            raise HTTPException(404, "Modèle introuvable")
        return {"ok": True}

    @router.post("/recurring-invoices/{rid}/run-now")
    async def run_now(rid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        r = await db.recurring_invoices.find_one({"id": rid}, {"_id": 0})
        if not r or not r.get("active"):
            raise HTTPException(404, "Modèle introuvable ou inactif")
        result = await _claim_and_run(r, user, datetime.now(timezone.utc).date(), force=True)
        if not result:
            raise HTTPException(409, "Échéance déjà générée ou modèle terminé")
        if result.get("failed"):
            raise HTTPException(500, f"Génération échouée : {result['error']}")
        return result

    async def run_due(today: Optional[date] = None) -> dict:
        today = today or datetime.now(timezone.utc).date()
        due = await db_raw.recurring_invoices.find(
            {"active": True, "next_run_date": {"$lte": today.isoformat()}}, {"_id": 0}
        ).to_list(5000)
        done, errors = 0, 0
        for r in due:
            owner = await db_raw.users.find_one({"id": r["owner_id"]}, {"_id": 0, "password": 0})
            if not owner:
                continue
            # Rattrapage borné : au plus 12 échéances manquées par passage.
            for _ in range(12):
                res = await _claim_and_run(r, owner, today)
                if not res:
                    break
                if res.get("failed"):
                    errors += 1
                    break
                done += 1
                r = await db_raw.recurring_invoices.find_one({"id": r["id"]}, {"_id": 0})
                if not r or not r.get("active"):
                    break
        return {"generated": done, "errors": errors}

    router.run_due = run_due  # exposé pour les tests et le cron

    @router.post("/cron/recurring-invoices")
    async def cron_recurring(authorization: Optional[str] = Header(None)):
        secret = deps.cron_secret()
        if not secret or not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "auth manquant")
        if not hmac.compare_digest(authorization.split(" ", 1)[1], secret):
            raise HTTPException(401, "token invalide")
        asyncio.create_task(run_due())
        return {"status": "queued"}

    return router
