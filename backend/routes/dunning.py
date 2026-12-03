"""Relances automatiques des impayés, à partir de l'échéance.

  - GET  /api/dunning/config               scénario de l'organisation
  - PUT  /api/dunning/config               (gérant)
  - GET  /api/dunning/preview              relances qui partiraient aujourd'hui (rien n'est envoyé)
  - POST /api/dunning/run-now              lance le scénario maintenant (gérant)
  - GET  /api/dunning/history              journal des relances
  - PUT  /api/dunning/pause/{eid}          suspend ou reprend les relances d'un client
  - POST /api/cron/dunning                 tâche planifiée quotidienne (Bearer)
  - GET  /api/public/orders/pay/{token}    lien de paiement durable : redirige vers Stripe

Le lien de paiement reste valable tant que la commande n'est pas réglée : à
chaque clic, une session Stripe récente est réutilisée ou une nouvelle est créée.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timezone
from html import escape
from types import SimpleNamespace
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from analytics.dunning import DEFAULT_CONFIG, plan, render, validate_steps, values_for

logger = logging.getLogger("bevid.dunning")
_SEND_CONCURRENCY = 5


class StepIn(BaseModel):
    offset_days: int
    label: str = ""
    subject: str = ""
    body: str


class ConfigIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    channel: Literal["email", "sms"] = "email"
    max_days_overdue: int = Field(default=90, ge=1, le=730)
    min_amount: float = Field(default=1.0, ge=0)
    steps: List[StepIn]


class PauseIn(BaseModel):
    paused: bool


def _phone(p: str) -> str:
    p = (p or "").replace(" ", "").replace(".", "")
    if p and not p.startswith("+"):
        p = "+33" + p.lstrip("0")
    return p


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, set_current_org,
    send_email, send_sms, frontend_url, cron_secret, signing_secret,
    order_checkout (async (order, origin) -> url | None, None si Stripe absent)."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    # ---------- Jeton de paiement (sans stockage) ----------
    def pay_token(org_id: str, oid: str) -> str:
        sig = hmac.new(deps.signing_secret().encode(), f"pay.{org_id}.{oid}".encode(), hashlib.sha256).hexdigest()[:32]
        return f"{org_id}.{oid}.{sig}"

    def _verify_pay(token: str):
        parts = token.split(".")
        if len(parts) != 3:
            raise HTTPException(404, "Lien invalide")
        org_id, oid, sig = parts
        if not hmac.compare_digest(pay_token(org_id, oid).split(".")[-1], sig):
            raise HTTPException(404, "Lien invalide")
        return org_id, oid

    router.pay_token = pay_token

    # ---------- Configuration ----------
    async def _config() -> dict:
        doc = await db.org_settings.find_one({"id": "dunning"}, {"_id": 0})
        cfg = {**DEFAULT_CONFIG, **((doc or {}).get("value") or {})}
        return cfg

    async def _default_terms() -> int:
        g = await db.org_settings.find_one({"id": "global"}, {"_id": 0, "default_payment_terms_days": 1})
        return int((g or {}).get("default_payment_terms_days") or 30)

    @router.get("/dunning/config")
    async def get_config(user=Depends(deps.get_current_user)):
        return await _config()

    @router.put("/dunning/config")
    async def put_config(data: ConfigIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        try:
            steps = validate_steps([s.model_dump() for s in data.steps])
        except (ValueError, TypeError) as e:
            raise HTTPException(422, str(e))
        value = {**data.model_dump(), "steps": steps}
        await db.org_settings.update_one(
            {"id": "dunning"},
            {"$set": {"id": "dunning", "value": value, "org_id": user["org_id"], "updated_at": deps.now_iso()}},
            upsert=True)
        await deps.audit_log(user["id"], "dunning_config", {"enabled": data.enabled, "channel": data.channel})
        return await _config()

    # ---------- Calcul ----------
    async def _plan_today(cfg: dict) -> list:
        orders = await db.orders.find(
            {"status": {"$ne": "annule"}, "payment_status": {"$nin": ["paid", "refunded"]}},
            {"_id": 0, "id": 1, "org_id": 1, "client_id": 1, "client_name": 1, "total": 1, "paid_amount": 1,
             "payment_status": 1, "status": 1, "created_at": 1, "dunning": 1, "agent_id": 1},
        ).to_list(50000)
        ids = list({o.get("client_id") for o in orders if o.get("client_id")})
        clients = {}
        if ids:
            proj = {"_id": 0, "id": 1, "name": 1, "contact_name": 1, "payment_terms_days": 1, "email": 1,
                    "invoice_email": 1, "phone": 1, "phone_mobile": 1, "dunning_paused": 1}
            for c in await db.clients.find({"id": {"$in": ids}}, proj).to_list(len(ids)):
                clients[c["id"]] = c
            for e in await db.establishments.find({"id": {"$in": ids}}, proj).to_list(len(ids)):
                clients[e["id"]] = e
        return plan(orders, clients, cfg, await _default_terms(), datetime.now(timezone.utc).date())

    def _recipient(item: dict, channel: str) -> str:
        c = item["client"]
        if channel == "sms":
            return _phone(c.get("phone_mobile") or c.get("phone") or "")
        e = (c.get("invoice_email") or c.get("email") or "").strip()
        return e if "@" in e else ""

    def _link(org_id: str, oid: str, channel: str) -> str:
        base = deps.frontend_url()
        if not getattr(deps, "pay_enabled", lambda: False)():
            return ""
        if channel == "email" and not base.startswith("https://"):
            return ""  # les e-mails n'acceptent que des liens https
        return f"{base}/api/public/orders/pay/{pay_token(org_id, oid)}"

    def _messages(item: dict, channel: str, org_id: str) -> tuple:
        link = _link(org_id, item["order"]["id"], channel)
        vals = values_for(item, link)
        step = item["step"]
        subject = render(step.get("subject") or "Relance de paiement", vals)
        text = render(step["body"], vals)
        if link and "{{lien}}" not in step["body"]:
            text += f"\n\nRégler en ligne : {link}"
        html = ("<div style='font-family:Arial,sans-serif;color:#222;line-height:1.55;max-width:560px'>"
                + "<p>" + escape(text.split("\n\nRégler en ligne")[0]).replace("\n\n", "</p><p>").replace("\n", "<br/>") + "</p>")
        if link:
            html += (f"<p style='margin:24px 0'><a href='{escape(link)}' style='background:#4A154B;color:#fff;"
                     "padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600'>Régler en ligne</a></p>")
        html += "</div>"
        return subject, text, html

    @router.get("/dunning/preview")
    async def preview(user=Depends(deps.get_current_user)):
        _require_manager(user)
        cfg = await _config()
        items = await _plan_today(cfg)
        out = []
        for it in items[:200]:
            subject, text, _ = _messages(it, cfg["channel"], user["org_id"])
            out.append({"order_id": it["order"]["id"], "client_name": it["client"].get("name") or it["order"].get("client_name"),
                        "amount": it["amount"], "due_date": it["due_date"], "days_from_due": it["days_from_due"],
                        "step": it["step"]["label"], "offset_days": it["step"]["offset_days"],
                        "to": _recipient(it, cfg["channel"]) or None, "subject": subject, "text": text})
        return {"enabled": cfg["enabled"], "channel": cfg["channel"], "count": len(items), "items": out}

    # ---------- Envoi ----------
    async def _send_one(item: dict, cfg: dict, org_id: str) -> str:
        o, step = item["order"], item["step"]
        off = str(int(step["offset_days"]))
        to = _recipient(item, cfg["channel"])
        log = {"id": uuid.uuid4().hex, "org_id": org_id, "order_id": o["id"], "client_id": o.get("client_id"),
               "client_name": item["client"].get("name") or o.get("client_name"), "amount": item["amount"],
               "offset_days": int(off), "step": step["label"], "channel": cfg["channel"], "to": to,
               "created_at": deps.now_iso()}
        if not to:
            await db_raw.dunning_log.insert_one({**log, "status": "skipped", "error": "coordonnée manquante"})
            return "skipped"
        # Réservation atomique de l'étape : deux passages simultanés n'envoient qu'une fois.
        claim = await db_raw.orders.update_one(
            {"id": o["id"], "org_id": org_id, f"dunning.sent.{off}": {"$exists": False}},
            {"$set": {f"dunning.sent.{off}": deps.now_iso(), "dunning.last_step": int(off)}})
        if claim.modified_count == 0:
            return "duplicate"
        subject, text, html = _messages(item, cfg["channel"], org_id)
        try:
            if cfg["channel"] == "sms":
                r = await deps.send_sms(to, text[:640])
                if not r.get("ok"):
                    raise RuntimeError(r.get("reason") or "SMS refusé")
                if r.get("simulated"):
                    log["simulated"] = True
            else:
                await deps.send_email(to=to, subject=subject, html=html)
        except Exception as e:  # noqa: BLE001 — l'échec libère l'étape pour le prochain passage
            detail = getattr(e, "detail", None) or str(e)
            await db_raw.orders.update_one({"id": o["id"], "org_id": org_id}, {"$unset": {f"dunning.sent.{off}": ""}})
            await db_raw.dunning_log.insert_one({**log, "status": "failed", "error": str(detail)[:300]})
            return "failed"
        await db_raw.dunning_log.insert_one({**log, "status": "sent"})
        return "sent"

    async def run_org(org_id: str) -> dict:
        deps.set_current_org(org_id)
        cfg = await _config()
        if not cfg.get("enabled"):
            return {"enabled": False}
        items = await _plan_today(cfg)
        sem = asyncio.Semaphore(_SEND_CONCURRENCY)
        counts = {"sent": 0, "failed": 0, "skipped": 0, "duplicate": 0}

        async def worker(it):
            async with sem:
                counts[await _send_one(it, cfg, org_id)] += 1

        await asyncio.gather(*(worker(it) for it in items))
        return {"enabled": True, "planned": len(items), **counts}

    router.run_org = run_org

    async def run_all() -> dict:
        orgs = await db_raw.org_settings.find({"id": "dunning", "value.enabled": True}, {"_id": 0, "org_id": 1}).to_list(10000)
        done = {}
        for d in orgs:
            if not d.get("org_id"):
                continue
            try:
                done[d["org_id"]] = await run_org(d["org_id"])
            except Exception:  # noqa: BLE001
                logger.exception("dunning org %s", d["org_id"])
        return done

    router.run_all = run_all

    @router.post("/dunning/run-now")
    async def run_now(user=Depends(deps.get_current_user)):
        _require_manager(user)
        cfg = await _config()
        if not cfg.get("enabled"):
            raise HTTPException(409, "Activez d'abord les relances automatiques")
        res = await run_org(user["org_id"])
        await deps.audit_log(user["id"], "dunning_run", res)
        return res

    @router.post("/cron/dunning")
    async def cron(authorization: Optional[str] = Header(None)):
        secret = deps.cron_secret()
        if not secret or not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "auth manquant")
        if not hmac.compare_digest(authorization.split(" ", 1)[1], secret):
            raise HTTPException(401, "token invalide")
        asyncio.create_task(run_all())
        return {"status": "queued"}

    @router.get("/dunning/history")
    async def history(limit: int = 100, order_id: Optional[str] = None, user=Depends(deps.get_current_user)):
        q: dict = {}
        if order_id:
            q["order_id"] = order_id
        return await db.dunning_log.find(q, {"_id": 0}).sort("created_at", -1).to_list(max(1, min(limit, 500)))

    @router.put("/dunning/pause/{eid}")
    async def pause(eid: str, data: PauseIn, user=Depends(deps.get_current_user)):
        found = False
        for coll in (db.establishments, db.clients):
            obj = await coll.find_one({"id": eid}, {"_id": 0, "id": 1, "assigned_to": 1})
            if not obj:
                continue
            if user["role"] != "manager" and obj.get("assigned_to") not in (None, user["id"]):
                raise HTTPException(404, "Client introuvable")
            await coll.update_one({"id": eid}, {"$set": {"dunning_paused": data.paused,
                                                         "dunning_paused_at": deps.now_iso() if data.paused else None}})
            found = True
        if not found:
            raise HTTPException(404, "Client introuvable")
        await deps.audit_log(user["id"], "dunning_pause", {"id": eid, "paused": data.paused})
        return {"ok": True, "paused": data.paused}

    # ---------- Lien de paiement public ----------
    @router.get("/public/orders/pay/{token}")
    async def public_pay(token: str, request: Request):
        ip = deps.client_ip(request)
        allowed, _ = deps.rl_check("public_pay", f"ip:{ip}", 30, 15)
        if not allowed:
            raise HTTPException(429, "Trop de requêtes")
        deps.rl_record("public_pay", f"ip:{ip}")
        org_id, oid = _verify_pay(token)
        o = await db_raw.orders.find_one({"id": oid, "org_id": org_id}, {"_id": 0})
        if not o:
            raise HTTPException(404, "Commande introuvable")
        if o.get("payment_status") == "paid":
            return HTMLResponse(_page("Cette commande est déjà réglée. Merci !"), status_code=200)
        url = await deps.order_checkout(o, deps.frontend_url())
        if not url:
            return HTMLResponse(_page("Le paiement en ligne n'est pas disponible. Contactez votre fournisseur."),
                                status_code=503)
        return RedirectResponse(url, status_code=303)

    return router


def _page(msg: str) -> str:
    return ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Paiement</title><body style='font-family:Arial,sans-serif;max-width:480px;margin:64px auto;"
            f"padding:0 16px;text-align:center;color:#222'><p>{escape(msg)}</p></body>")
