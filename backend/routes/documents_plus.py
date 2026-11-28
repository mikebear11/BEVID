"""Documents commerciaux : suivi d'ouverture et échéancier de paiement.

Suivi d'ouverture
  - POST /api/documents/{did}/share        lien public de consultation (jeton)
  - POST /api/documents/{did}/send-email   envoi du lien par e-mail (+ pixel d'ouverture)
  - GET  /api/documents/{did}/tracking     vues, ouvertures d'e-mail, envois
  - GET  /api/public/documents/{token}     consultation publique (enregistre une vue)
  - GET  /api/public/documents/{token}/pdf PDF public (enregistre un téléchargement)
  - GET  /api/public/documents/{token}/open.gif  pixel d'ouverture d'e-mail

  À la première consultation, le commercial auteur reçoit une notification.

Échéancier de paiement (facture, proforma, devis)
  - PUT  /api/documents/{did}/payment-schedule   définit ou découpe l'échéancier
  - POST /api/documents/{did}/payment-schedule/{iid}/paid   marque une échéance réglée
  - GET  /api/payments/installments              échéances à venir et en retard

Le module ne référence pas server.py : ses dépendances sont injectées par
`build_router()`, comme routes/telemetry.py.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from html import escape
from types import SimpleNamespace
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

# GIF transparent 1×1.
_PIXEL = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"
)
_MAX_EVENTS = 200          # historique conservé par document
_SCHEDULE_TYPES = {"facture", "proforma", "devis"}
_SHAREABLE_STATUSES_BLOCKED = {"brouillon", "annule"}


class Installment(BaseModel):
    due_date: str
    amount: float = Field(gt=0)


class ScheduleIn(BaseModel):
    """Soit `installments` explicites, soit un découpage automatique."""
    installments: Optional[List[Installment]] = None
    count: Optional[int] = Field(default=None, ge=1, le=36)
    interval_days: int = Field(default=30, ge=1, le=366)
    first_due_date: Optional[str] = None


class SendEmailIn(BaseModel):
    to: Optional[str] = None
    message: Optional[str] = ""


class InstallmentPaidIn(BaseModel):
    paid_at: Optional[str] = None


def split_amount(total: float, count: int) -> List[float]:
    """Découpe un total en `count` montants au centime, le reliquat sur la dernière."""
    cents = round(total * 100)
    base = cents // count
    parts = [base] * count
    parts[-1] += cents - base * count
    return [p / 100 for p in parts]


def build_schedule(data: ScheduleIn, total_ttc: float, today: date) -> List[dict]:
    """Valide et normalise un échéancier. Lève ValueError avec un message clair."""
    if data.installments:
        items = []
        for inst in data.installments:
            try:
                d = date.fromisoformat(inst.due_date[:10])
            except ValueError:
                raise ValueError(f"Date d'échéance invalide : {inst.due_date}")
            items.append((d, round(inst.amount, 2)))
    elif data.count:
        start = today + timedelta(days=data.interval_days)
        if data.first_due_date:
            try:
                start = date.fromisoformat(data.first_due_date[:10])
            except ValueError:
                raise ValueError("Première échéance invalide")
        amounts = split_amount(total_ttc, data.count)
        items = [(start + timedelta(days=i * data.interval_days), a) for i, a in enumerate(amounts)]
    else:
        raise ValueError("Fournir des échéances ou un nombre d'échéances")

    dates = [d for d, _ in items]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise ValueError("Les échéances doivent être à des dates distinctes et croissantes")
    total = round(sum(a for _, a in items), 2)
    if abs(total - round(total_ttc, 2)) > 0.01:
        raise ValueError(f"La somme des échéances ({total:.2f} €) doit égaler le total TTC ({total_ttc:.2f} €)")
    return [
        {"id": uuid.uuid4().hex[:12], "due_date": d.isoformat(), "amount": a, "paid_at": None}
        for d, a in items
    ]


def _hash_ip(ip: str) -> str:
    return hashlib.sha256((ip or "").encode()).hexdigest()[:16]


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, send_email,
    queue_notification, render_pdf, get_org_legal, set_current_org,
    frontend_url, client_ip, rl_check, rl_record."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    async def _get_doc(did: str, user: dict) -> dict:
        doc = await db.business_documents.find_one({"id": did}, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Document introuvable")
        if user["role"] != "manager" and doc.get("owner_id") != user["id"]:
            raise HTTPException(404, "Document introuvable")
        return doc

    async def _ensure_token(doc: dict) -> str:
        if doc.get("share_token"):
            return doc["share_token"]
        token = secrets.token_urlsafe(24)
        await db.business_documents.update_one(
            {"id": doc["id"]}, {"$set": {"share_token": token, "shared_at": deps.now_iso()}}
        )
        return token

    # ---------------- Suivi d'ouverture ----------------

    @router.post("/documents/{did}/share")
    async def share_document(did: str, user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        if doc.get("status") in _SHAREABLE_STATUSES_BLOCKED:
            raise HTTPException(422, "Émettez le document avant de le partager")
        token = await _ensure_token(doc)
        return {"token": token, "url_path": f"/d/{token}", "url": f"{deps.frontend_url()}/d/{token}"}

    @router.post("/documents/{did}/send-email")
    async def send_document_email(did: str, data: SendEmailIn, user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        if doc.get("status") in _SHAREABLE_STATUSES_BLOCKED:
            raise HTTPException(422, "Émettez le document avant de l'envoyer")
        to = (data.to or (doc.get("client_snapshot") or {}).get("invoice_email") or "").strip()
        if not to or "@" not in to:
            raise HTTPException(422, "Adresse e-mail du destinataire manquante")
        base = deps.frontend_url()
        if not base.startswith("https://"):
            raise HTTPException(503, "FRONTEND_URL doit être une URL https pour envoyer des liens")
        token = await _ensure_token(doc)
        label = doc.get("doc_type_label") or doc.get("doc_type", "document").replace("_", " ")
        number = escape(doc.get("number") or "")
        client = escape((doc.get("client_snapshot") or {}).get("name") or "")
        msg = escape(data.message or "").replace("\n", "<br/>")
        link = f"{base}/d/{token}"
        html = (
            "<div style='font-family:Arial,sans-serif;color:#222;line-height:1.55;max-width:560px'>"
            f"<p>Bonjour{(' ' + client) if client else ''},</p>"
            f"<p>{msg or f'Veuillez trouver votre {escape(label)} n° {number}.'}</p>"
            f"<p><b>Montant TTC : {float(doc.get('total_ttc') or 0):.2f} €</b></p>"
            f"<p style='margin:24px 0'><a href='{link}' style='background:#4A154B;color:#fff;padding:12px 20px;"
            "border-radius:8px;text-decoration:none;font-weight:600'>Consulter le document</a></p>"
            f"<img src='{base}/api/public/documents/{token}/open.gif' width='1' height='1' alt=''/>"
            "</div>"
        )
        subject = f"{label.capitalize()} {doc.get('number') or ''}".strip()
        try:
            email_id = await deps.send_email(to=to, subject=subject, html=html)
        except ValueError as e:
            raise HTTPException(422, str(e))
        event = {"at": deps.now_iso(), "to": to, "by": user["id"], "email_id": email_id}
        updates = {"$push": {"sent_emails": {"$each": [event], "$slice": -_MAX_EVENTS}}}
        if doc.get("status") in ("emis",) and doc.get("doc_type") == "devis":
            updates["$set"] = {"status": "envoye"}
        await db.business_documents.update_one({"id": did}, updates)
        await deps.audit_log(user["id"], "document_send_email", {"id": did, "to": to})
        return {"ok": True, "to": to, "email_id": email_id}

    async def send_document_email_internal(did: str, user: dict) -> dict:
        return await send_document_email(did, SendEmailIn(), user)

    router.send_document_email = send_document_email_internal

    @router.get("/documents/{did}/tracking")
    async def document_tracking(did: str, user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        views = doc.get("view_events") or []
        return {
            "shared": bool(doc.get("share_token")),
            "url_path": f"/d/{doc['share_token']}" if doc.get("share_token") else None,
            "view_count": doc.get("view_count", 0),
            "first_viewed_at": doc.get("first_viewed_at"),
            "last_viewed_at": doc.get("last_viewed_at"),
            "email_open_count": doc.get("email_open_count", 0),
            "first_email_open_at": doc.get("first_email_open_at"),
            "pdf_download_count": doc.get("pdf_download_count", 0),
            "sent_emails": doc.get("sent_emails") or [],
            "recent_views": views[-20:][::-1],
        }

    async def _public_doc(token: str, request: Request) -> dict:
        ip = deps.client_ip(request)
        allowed, _ = deps.rl_check("public_doc", f"ip:{ip}", 120, 15)
        if not allowed:
            raise HTTPException(429, "Trop de requêtes")
        deps.rl_record("public_doc", f"ip:{ip}")
        if not token or len(token) < 16:
            raise HTTPException(404, "Lien invalide")
        doc = await db_raw.business_documents.find_one({"share_token": token}, {"_id": 0})
        if not doc or doc.get("status") == "annule":
            raise HTTPException(404, "Lien invalide")
        deps.set_current_org(doc.get("org_id"))
        return doc

    async def _record(doc: dict, kind: str, request: Request) -> None:
        now = deps.now_iso()
        counter = {"view": "view_count", "email_open": "email_open_count", "pdf": "pdf_download_count"}[kind]
        first = {"view": "first_viewed_at", "email_open": "first_email_open_at", "pdf": "first_pdf_at"}[kind]
        event = {"at": now, "kind": kind, "ip": _hash_ip(deps.client_ip(request)),
                 "ua": (request.headers.get("user-agent") or "")[:120]}
        upd = {"$inc": {counter: 1}, "$push": {"view_events": {"$each": [event], "$slice": -_MAX_EVENTS}}}
        if kind == "view":
            upd["$set"] = {"last_viewed_at": now}
        res = await db_raw.business_documents.update_one(
            {"id": doc["id"], first: None}, {**upd, "$set": {**upd.get("$set", {}), first: now}}
        )
        if res.matched_count == 0:
            await db_raw.business_documents.update_one({"id": doc["id"]}, upd)
            return
        if kind == "view" and getattr(deps, "fire_event", None):
            deps.fire_event(doc.get("org_id"), "document.viewed",
                            {"id": doc["id"], "number": doc.get("number"), "doc_type": doc.get("doc_type"),
                             "client_id": doc.get("client_id"), "viewed_at": now})
        # Première occurrence : prévenir l'auteur.
        if doc.get("owner_id") and kind in ("view", "email_open"):
            label = doc.get("number") or doc.get("doc_type")
            client = (doc.get("client_snapshot") or {}).get("name") or "Le client"
            what = "a ouvert" if kind == "view" else "a ouvert l'e-mail de"
            try:
                await deps.queue_notification(
                    doc["owner_id"], doc.get("org_id"), "document_viewed",
                    {"title": f"{client} {what} {label}", "document_id": doc["id"], "url": "/documents"},
                )
            except Exception:  # une notification ratée ne casse jamais la consultation
                pass

    @router.get("/public/documents/{token}")
    async def public_document(token: str, request: Request):
        doc = await _public_doc(token, request)
        await _record(doc, "view", request)
        legal = await deps.get_org_legal(doc["org_id"])
        return {
            "doc_type": doc.get("doc_type"),
            "number": doc.get("number"),
            "status": doc.get("status"),
            "emitted_at": doc.get("emitted_at"),
            "due_date": doc.get("due_date"),
            "validity_days": doc.get("validity_days"),
            "client_name": (doc.get("client_snapshot") or {}).get("name"),
            "lines": [
                {k: line.get(k) for k in ("designation", "format", "quantity", "unit", "unit_price",
                                          "discount_pct", "tva_rate", "is_deposit", "line_total_ht")}
                for line in doc.get("lines") or []
            ],
            "total_ht": doc.get("total_ht"),
            "tva_breakdown": doc.get("tva_breakdown") or [],
            "total_ttc": doc.get("total_ttc"),
            "payment_schedule": [
                {k: i.get(k) for k in ("due_date", "amount", "paid_at")} for i in doc.get("payment_schedule") or []
            ],
            "seller": {k: legal.get(k) for k in ("company_name", "legal_name", "city", "invoice_email", "invoice_phone")},
        }

    @router.get("/public/documents/{token}/pdf")
    async def public_document_pdf(token: str, request: Request):
        doc = await _public_doc(token, request)
        await _record(doc, "pdf", request)
        legal = await deps.get_org_legal(doc["org_id"])
        try:
            pdf = deps.render_pdf(doc, legal)
        except Exception:
            raise HTTPException(500, "Rendu PDF impossible")
        name = f"{doc.get('number') or 'document'}.pdf"
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{name}"'})

    @router.get("/public/documents/{token}/open.gif")
    async def public_document_pixel(token: str, request: Request):
        try:
            doc = await _public_doc(token, request)
            await _record(doc, "email_open", request)
        except HTTPException:
            pass  # le pixel répond toujours, sans révéler si le jeton existe
        return Response(content=_PIXEL, media_type="image/gif",
                        headers={"Cache-Control": "no-store, max-age=0"})

    # ---------------- Échéancier ----------------

    @router.put("/documents/{did}/payment-schedule")
    async def set_payment_schedule(did: str, data: ScheduleIn, user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        if doc.get("doc_type") not in _SCHEDULE_TYPES:
            raise HTTPException(422, "Échéancier possible sur devis, proforma et facture")
        if doc.get("doc_type") == "facture" and doc.get("status") != "brouillon":
            raise HTTPException(409, "Facture émise : l'échéancier ne peut plus changer")
        total = float(doc.get("total_ttc") or 0)
        if total <= 0:
            raise HTTPException(422, "Le document n'a pas de montant")
        try:
            schedule = build_schedule(data, total, datetime.now(timezone.utc).date())
        except ValueError as e:
            raise HTTPException(422, str(e))
        await db.business_documents.update_one(
            {"id": did}, {"$set": {"payment_schedule": schedule, "updated_at": deps.now_iso()}}
        )
        await deps.audit_log(user["id"], "document_payment_schedule", {"id": did, "count": len(schedule)})
        return {"payment_schedule": schedule}

    @router.delete("/documents/{did}/payment-schedule")
    async def clear_payment_schedule(did: str, user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        if doc.get("doc_type") == "facture" and doc.get("status") != "brouillon":
            raise HTTPException(409, "Facture émise : l'échéancier ne peut plus changer")
        await db.business_documents.update_one({"id": did}, {"$unset": {"payment_schedule": ""}})
        return {"ok": True}

    @router.post("/documents/{did}/payment-schedule/{iid}/paid")
    async def mark_installment_paid(did: str, iid: str, data: InstallmentPaidIn,
                                    user=Depends(deps.get_current_user)):
        doc = await _get_doc(did, user)
        schedule = doc.get("payment_schedule") or []
        if not any(i["id"] == iid for i in schedule):
            raise HTTPException(404, "Échéance introuvable")
        paid_at = (data.paid_at or deps.now_iso())[:10]
        for i in schedule:
            if i["id"] == iid:
                i["paid_at"] = paid_at
        sets = {"payment_schedule": schedule, "updated_at": deps.now_iso()}
        if all(i.get("paid_at") for i in schedule) and doc.get("doc_type") == "facture":
            sets["status"] = "solde"
            sets["paid_at"] = paid_at
        await db.business_documents.update_one({"id": did}, {"$set": sets})
        await deps.audit_log(user["id"], "installment_paid", {"id": did, "installment": iid})
        return {"payment_schedule": schedule, "status": sets.get("status", doc.get("status"))}

    @router.get("/payments/installments")
    async def list_installments(scope: str = "open", days: int = 30, user=Depends(deps.get_current_user)):
        """`scope` : open (non réglées), overdue (en retard), upcoming (dans `days` jours)."""
        q = {"payment_schedule.0": {"$exists": True}, "status": {"$nin": ["brouillon", "annule"]}}
        if user["role"] != "manager":
            q["owner_id"] = user["id"]
        docs = await db.business_documents.find(
            q, {"_id": 0, "id": 1, "number": 1, "doc_type": 1, "client_id": 1,
                "client_snapshot.name": 1, "payment_schedule": 1}
        ).to_list(5000)
        today = datetime.now(timezone.utc).date()
        horizon = today + timedelta(days=max(0, min(days, 366)))
        items = []
        for d in docs:
            for i in d.get("payment_schedule") or []:
                if i.get("paid_at"):
                    continue
                due = date.fromisoformat(i["due_date"][:10])
                late = (today - due).days
                if scope == "overdue" and late <= 0:
                    continue
                if scope == "upcoming" and not (today <= due <= horizon):
                    continue
                items.append({
                    "document_id": d["id"], "number": d.get("number"), "doc_type": d.get("doc_type"),
                    "client_id": d.get("client_id"), "client_name": (d.get("client_snapshot") or {}).get("name"),
                    "installment_id": i["id"], "due_date": i["due_date"], "amount": i["amount"],
                    "days_late": max(0, late),
                })
        items.sort(key=lambda x: x["due_date"])
        return {"count": len(items), "total": round(sum(x["amount"] for x in items), 2), "items": items}

    return router
