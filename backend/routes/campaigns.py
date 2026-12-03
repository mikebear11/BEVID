"""Campagnes e-mail et SMS, avec consentement et désinscription.

Consentement (sur l'établissement, champ `marketing`)
  - PUT  /api/marketing/consent/{eid}       opt-in e-mail / SMS, source, date
  - POST /api/public/unsubscribe/{token}    désinscription en un clic (jeton signé)
  - GET  /api/public/unsubscribe/{token}    lecture du jeton (page de confirmation)
  Seuls les établissements ayant donné leur accord pour le canal sont ciblés.

Campagnes
  - GET/POST /api/campaigns, GET/PATCH/DELETE /api/campaigns/{cid}
  - POST /api/campaigns/{cid}/audience     effectif et échantillon, consentement appliqué
  - POST /api/campaigns/{cid}/test         envoi de test à une adresse ou un numéro
  - POST /api/campaigns/{cid}/send         envoi immédiat, ou planifié si `scheduled_at`
  - POST /api/cron/campaigns               envoie les campagnes planifiées échues
  - GET  /api/public/campaigns/open/{mid}.gif  pixel d'ouverture

Chaque destinataire donne un message `campaign_messages` unique : un envoi
interrompu puis relancé ne renvoie jamais deux fois au même établissement.
Variables utilisables dans le texte : {{nom}}, {{ville}}, {{contact}}.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import uuid
from datetime import datetime, timezone
from html import escape
from types import SimpleNamespace
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("bevid.campaigns")

_PIXEL = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"
)
_VAR_RE = re.compile(r"\{\{\s*(nom|ville|contact)\s*\}\}")
_SEND_CONCURRENCY = 5
_SMS_MAX = 480  # 3 SMS concaténés


class Audience(BaseModel):
    model_config = ConfigDict(extra="ignore")
    types: List[str] = []
    cities: List[str] = []
    tags: List[str] = []
    establishment_ids: List[str] = []


class CampaignIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=120)
    channel: Literal["email", "sms"]
    subject: Optional[str] = Field(default="", max_length=150)
    body: str = Field(min_length=1, max_length=10000)
    audience: Audience = Audience()
    scheduled_at: Optional[str] = None


class CampaignPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None
    audience: Optional[Audience] = None
    scheduled_at: Optional[str] = None


class ConsentIn(BaseModel):
    email_opt_in: Optional[bool] = None
    sms_opt_in: Optional[bool] = None
    source: str = Field(default="saisie manuelle", max_length=120)


class TestIn(BaseModel):
    to: str


def render(body: str, est: dict) -> str:
    values = {"nom": est.get("name") or "", "ville": est.get("city") or "",
              "contact": est.get("contact_name") or ""}
    return _VAR_RE.sub(lambda m: values[m.group(1)], body)


def recipient_for(est: dict, channel: str) -> Optional[str]:
    if channel == "email":
        emails = [est.get("email")] + [c.get("email") for c in est.get("contacts") or [] if c.get("is_primary")]
        emails += [c.get("email") for c in est.get("contacts") or []]
        return next((e.strip() for e in emails if e and "@" in e), None)
    phones = [est.get("phone_mobile"), est.get("phone")] + [c.get("phone_mobile") or c.get("phone")
                                                            for c in est.get("contacts") or []]
    for p in phones:
        if not p:
            continue
        digits = re.sub(r"[^\d+]", "", p)
        if digits.startswith("0") and len(digits) == 10:
            digits = "+33" + digits[1:]
        if digits.startswith("+") and 10 <= len(digits) <= 16:
            return digits
    return None


def audience_query(aud: Audience, channel: str) -> dict:
    q: dict = {"active": {"$ne": False}, f"marketing.{channel}_opt_in": True}
    if aud.types:
        q["type"] = {"$in": aud.types}
    if aud.cities:
        q["city"] = {"$in": aud.cities}
    if aud.tags:
        q["tags"] = {"$in": aud.tags}
    if aud.establishment_ids:
        q["id"] = {"$in": aud.establishment_ids}
    return q


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, send_email, send_sms,
    set_current_org, frontend_url, cron_secret, signing_secret."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    # ---------- Jetons de désinscription (sans stockage) ----------
    def unsubscribe_token(org_id: str, eid: str, channel: str) -> str:
        msg = f"{org_id}.{eid}.{channel}"
        sig = hmac.new(deps.signing_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()[:32]
        return f"{msg}.{sig}"

    def _verify(token: str):
        parts = token.split(".")
        if len(parts) != 4 or parts[2] not in ("email", "sms"):
            raise HTTPException(404, "Lien invalide")
        org_id, eid, channel, sig = parts
        if not hmac.compare_digest(unsubscribe_token(org_id, eid, channel).split(".")[-1], sig):
            raise HTTPException(404, "Lien invalide")
        return org_id, eid, channel

    router.unsubscribe_token = unsubscribe_token

    @router.get("/public/unsubscribe/{token}")
    async def unsubscribe_info(token: str):
        org_id, eid, channel = _verify(token)
        est = await db_raw.establishments.find_one({"id": eid, "org_id": org_id}, {"_id": 0, "name": 1, "marketing": 1})
        if not est:
            raise HTTPException(404, "Lien invalide")
        return {"name": est.get("name"), "channel": channel,
                "subscribed": bool((est.get("marketing") or {}).get(f"{channel}_opt_in"))}

    @router.post("/public/unsubscribe/{token}")
    async def unsubscribe(token: str):
        org_id, eid, channel = _verify(token)
        res = await db_raw.establishments.update_one(
            {"id": eid, "org_id": org_id},
            {"$set": {f"marketing.{channel}_opt_in": False, f"marketing.{channel}_unsubscribed_at": deps.now_iso(),
                      "marketing.updated_at": deps.now_iso(), "marketing.source": "désinscription par lien"}},
        )
        if res.matched_count == 0:
            raise HTTPException(404, "Lien invalide")
        return {"ok": True, "channel": channel}

    @router.put("/marketing/consent/{eid}")
    async def set_consent(eid: str, data: ConsentIn, user=Depends(deps.get_current_user)):
        est = await db.establishments.find_one({"id": eid}, {"_id": 0, "id": 1, "assigned_to": 1})
        if not est:
            raise HTTPException(404, "Établissement introuvable")
        if user["role"] != "manager" and est.get("assigned_to") not in (None, user["id"]):
            raise HTTPException(404, "Établissement introuvable")
        sets = {"marketing.updated_at": deps.now_iso(), "marketing.source": data.source,
                "marketing.updated_by": user["id"]}
        for ch in ("email", "sms"):
            v = getattr(data, f"{ch}_opt_in")
            if v is not None:
                sets[f"marketing.{ch}_opt_in"] = v
                sets[f"marketing.{ch}_opt_in_at" if v else f"marketing.{ch}_unsubscribed_at"] = deps.now_iso()
        await db.establishments.update_one({"id": eid}, {"$set": sets})
        await deps.audit_log(user["id"], "marketing_consent", {"id": eid, "email": data.email_opt_in,
                                                               "sms": data.sms_opt_in, "source": data.source})
        fresh = await db.establishments.find_one({"id": eid}, {"_id": 0, "marketing": 1})
        return fresh.get("marketing") or {}

    # ---------- Campagnes ----------
    async def _get(cid: str) -> dict:
        c = await db.campaigns.find_one({"id": cid}, {"_id": 0})
        if not c:
            raise HTTPException(404, "Campagne introuvable")
        return c

    def _validate(channel: str, subject: Optional[str], body: str):
        if channel == "email" and not (subject or "").strip():
            raise HTTPException(422, "Objet obligatoire pour un e-mail")
        if channel == "sms" and len(body) > _SMS_MAX:
            raise HTTPException(422, f"SMS : {_SMS_MAX} caractères maximum")

    @router.get("/campaigns")
    async def list_campaigns(user=Depends(deps.get_current_user)):
        _require_manager(user)
        return await db.campaigns.find({}, {"_id": 0}).sort("created_at", -1).to_list(500)

    @router.post("/campaigns")
    async def create_campaign(data: CampaignIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        _validate(data.channel, data.subject, data.body)
        doc = {"id": str(uuid.uuid4()), "org_id": user["org_id"], **data.model_dump(), "status": "draft",
               "stats": {}, "created_by": user["id"], "created_at": deps.now_iso()}
        doc["scheduled_at"] = None
        await db.campaigns.insert_one(dict(doc))
        doc.pop("_id", None)
        return doc

    @router.get("/campaigns/{cid}")
    async def get_campaign(cid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        return await _get(cid)

    @router.patch("/campaigns/{cid}")
    async def update_campaign(cid: str, data: CampaignPatch, user=Depends(deps.get_current_user)):
        _require_manager(user)
        c = await _get(cid)
        if c["status"] not in ("draft", "scheduled"):
            raise HTTPException(409, "Campagne déjà envoyée")
        upd = data.model_dump(exclude_unset=True)
        merged = {**c, **upd}
        _validate(merged["channel"], merged.get("subject"), merged["body"])
        if upd:
            await db.campaigns.update_one({"id": cid}, {"$set": upd})
        return await _get(cid)

    @router.delete("/campaigns/{cid}")
    async def cancel_campaign(cid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        c = await _get(cid)
        if c["status"] in ("sending", "sent"):
            raise HTTPException(409, "Campagne déjà envoyée")
        await db.campaigns.update_one({"id": cid}, {"$set": {"status": "cancelled"}})
        return {"ok": True}

    @router.post("/campaigns/{cid}/audience")
    async def audience(cid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        c = await _get(cid)
        aud = Audience(**(c.get("audience") or {}))
        ests = await db.establishments.find(audience_query(aud, c["channel"]),
                                            {"_id": 0, "id": 1, "name": 1, "city": 1, "email": 1, "phone": 1,
                                             "phone_mobile": 1, "contacts": 1}).to_list(20000)
        reachable = [e for e in ests if recipient_for(e, c["channel"])]
        no_consent_q = audience_query(aud, c["channel"])
        no_consent_q.pop(f"marketing.{c['channel']}_opt_in")
        total = await db.establishments.count_documents(no_consent_q)
        return {"matching": total, "with_consent": len(ests), "reachable": len(reachable),
                "sample": [{"id": e["id"], "name": e["name"], "city": e.get("city")} for e in reachable[:10]]}

    def _email_html(c: dict, est: dict, mid: str, unsub: str) -> str:
        base = deps.frontend_url()
        paragraphs = "".join(f"<p>{escape(p).replace(chr(10), '<br/>')}</p>"
                             for p in render(c["body"], est).split("\n\n") if p.strip())
        return (
            "<div style='font-family:Arial,sans-serif;color:#222;line-height:1.55;max-width:560px'>"
            f"{paragraphs}"
            "<hr style='margin:24px 0;border:none;border-top:1px solid #eee'/>"
            f"<p style='font-size:12px;color:#888'>Vous recevez ce message car vous avez accepté nos informations "
            f"commerciales. <a href='{base}/unsubscribe/{unsub}'>Se désinscrire</a></p>"
            f"<img src='{base}/api/public/campaigns/open/{mid}.gif' width='1' height='1' alt=''/>"
            "</div>"
        )

    async def _send_one(c: dict, est: dict) -> str:
        to = recipient_for(est, c["channel"])
        if not to:
            return "skipped"
        existing = await db_raw.campaign_messages.find_one(
            {"campaign_id": c["id"], "establishment_id": est["id"]}, {"_id": 0, "status": 1})
        if existing and existing["status"] in ("sent", "sending"):
            return "duplicate"
        mid = uuid.uuid4().hex
        await db_raw.campaign_messages.update_one(
            {"campaign_id": c["id"], "establishment_id": est["id"]},
            {"$set": {"id": mid, "org_id": c["org_id"], "campaign_id": c["id"], "establishment_id": est["id"],
                      "to": to, "channel": c["channel"], "status": "sending", "created_at": deps.now_iso()}},
            upsert=True,
        )
        unsub = unsubscribe_token(c["org_id"], est["id"], c["channel"])
        try:
            if c["channel"] == "email":
                await deps.send_email(to=to, subject=render(c["subject"], est), html=_email_html(c, est, mid, unsub))
            else:
                text = f"{render(c['body'], est)}\nDésinscription : {deps.frontend_url()}/unsubscribe/{unsub}"
                r = await deps.send_sms(to, text)
                if not (r or {}).get("ok"):
                    raise RuntimeError((r or {}).get("reason") or "envoi SMS refusé")
        except Exception as e:  # noqa: BLE001
            detail = getattr(e, "detail", None) or str(e)
            await db_raw.campaign_messages.update_one({"id": mid}, {"$set": {"status": "failed",
                                                                             "error": str(detail)[:300]}})
            return "failed"
        await db_raw.campaign_messages.update_one({"id": mid}, {"$set": {"status": "sent", "sent_at": deps.now_iso()}})
        return "sent"

    async def deliver(cid: str) -> dict:
        c = await db_raw.campaigns.find_one({"id": cid}, {"_id": 0})
        claimed = await db_raw.campaigns.update_one(
            {"id": cid, "status": {"$in": ["draft", "scheduled"]}},
            {"$set": {"status": "sending", "started_at": deps.now_iso()}})
        if not c or claimed.modified_count == 0:
            return {"status": "ignored"}
        deps.set_current_org(c["org_id"])
        aud = Audience(**(c.get("audience") or {}))
        q = {**audience_query(aud, c["channel"]), "org_id": c["org_id"]}
        ests = await db_raw.establishments.find(q, {"_id": 0}).to_list(20000)
        sem = asyncio.Semaphore(_SEND_CONCURRENCY)
        counts = {"sent": 0, "failed": 0, "skipped": 0, "duplicate": 0}

        async def worker(est):
            async with sem:
                counts[await _send_one(c, est)] += 1

        await asyncio.gather(*(worker(e) for e in ests))
        stats = {"targeted": len(ests), **counts}
        await db_raw.campaigns.update_one({"id": cid}, {"$set": {"status": "sent", "sent_at": deps.now_iso(),
                                                                  "stats": stats}})
        return stats

    router.deliver = deliver

    @router.post("/campaigns/{cid}/test")
    async def send_test(cid: str, data: TestIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        c = await _get(cid)
        sample = {"id": "test", "name": "Établissement test", "city": "Ville", "contact_name": "Contact",
                  "email": data.to, "phone": data.to}
        if not recipient_for(sample, c["channel"]):
            raise HTTPException(422, "Destinataire de test invalide")
        try:
            if c["channel"] == "email":
                await deps.send_email(to=data.to, subject="[TEST] " + render(c["subject"], sample),
                                      html=_email_html(c, sample, "test", "test"))
            else:
                r = await deps.send_sms(recipient_for(sample, "sms"), "[TEST] " + render(c["body"], sample))
                if not (r or {}).get("ok"):
                    raise HTTPException(502, (r or {}).get("reason") or "Envoi SMS refusé")
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"ok": True}

    @router.post("/campaigns/{cid}/send")
    async def send_campaign(cid: str, scheduled_at: Optional[str] = None, user=Depends(deps.get_current_user)):
        _require_manager(user)
        c = await _get(cid)
        if c["status"] not in ("draft", "scheduled"):
            raise HTTPException(409, "Campagne déjà envoyée ou annulée")
        if scheduled_at:
            try:
                when = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(422, "Date de planification invalide")
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when <= datetime.now(timezone.utc):
                raise HTTPException(422, "La date de planification doit être future")
            await db.campaigns.update_one({"id": cid}, {"$set": {"status": "scheduled",
                                                                  "scheduled_at": when.isoformat()}})
            return await _get(cid)
        await deps.audit_log(user["id"], "campaign_send", {"id": cid})
        asyncio.create_task(deliver(cid))
        return {"status": "sending"}

    async def run_scheduled() -> int:
        now = datetime.now(timezone.utc).isoformat()
        due = await db_raw.campaigns.find({"status": "scheduled", "scheduled_at": {"$lte": now}},
                                          {"_id": 0, "id": 1}).to_list(100)
        for c in due:
            await deliver(c["id"])
        return len(due)

    router.run_scheduled = run_scheduled

    @router.post("/cron/campaigns")
    async def cron_campaigns(authorization: Optional[str] = Header(None)):
        secret = deps.cron_secret()
        if not secret or not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "auth manquant")
        if not hmac.compare_digest(authorization.split(" ", 1)[1], secret):
            raise HTTPException(401, "token invalide")
        asyncio.create_task(run_scheduled())
        return {"status": "queued"}

    @router.get("/campaigns/{cid}/messages")
    async def campaign_messages(cid: str, status: Optional[str] = None, user=Depends(deps.get_current_user)):
        _require_manager(user)
        await _get(cid)
        q = {"campaign_id": cid}
        if status:
            q["status"] = status
        msgs = await db.campaign_messages.find(q, {"_id": 0}).to_list(5000)
        opened = sum(1 for m in msgs if m.get("opened_at"))
        return {"count": len(msgs), "opened": opened, "items": msgs[:500]}

    @router.get("/public/campaigns/open/{mid}.gif")
    async def campaign_open(mid: str):
        if re.fullmatch(r"[0-9a-f]{32}", mid):
            await db_raw.campaign_messages.update_one({"id": mid, "opened_at": None},
                                                      {"$set": {"opened_at": deps.now_iso()}})
        return Response(content=_PIXEL, media_type="image/gif", headers={"Cache-Control": "no-store, max-age=0"})

    return router
