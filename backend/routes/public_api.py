"""API publique (v1) par clé, et webhooks sortants signés.

Clés d'API (manager)
  - GET/POST /api/api-keys, DELETE /api/api-keys/{kid}
  La clé complète n'est montrée qu'une fois, à la création. Seule son empreinte
  SHA-256 est stockée.

API v1 (en-tête `Authorization: Bearer bvd_…` ou `X-API-Key: bvd_…`)
  - GET  /api/v1/establishments[?updated_since=&limit=&after=]
  - GET  /api/v1/establishments/{id}
  - POST /api/v1/establishments                  (portée write)
  - GET  /api/v1/orders[?since=&limit=&after=]
  - GET  /api/v1/documents[?doc_type=&since=&limit=&after=]
  - GET  /api/v1/products
  Pagination par curseur : `after` = dernier `id` reçu, `next` dans la réponse.
  Limite : 600 requêtes par 15 minutes et par clé.

Webhooks (manager)
  - GET/POST /api/webhooks, DELETE /api/webhooks/{wid}, POST /api/webhooks/{wid}/test
  - GET /api/webhooks/{wid}/deliveries
  Événements : order.created, document.emitted, document.viewed,
  establishment.created, payment.received.
  Signature : en-tête `X-Bevid-Signature: sha256=<hex>` = HMAC-SHA256 du
  secret sur `<X-Bevid-Timestamp>.<corps>`. Trois tentatives (1 s, 5 s, 25 s).
  Seules les URL https vers une adresse publique sont acceptées.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from types import SimpleNamespace
from typing import List, Literal, Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("bevid.public_api")

EVENTS = ("order.created", "document.emitted", "document.viewed", "establishment.created", "payment.received")
_KEY_PREFIX = "bvd_"
_RETRY_DELAYS = (1, 5, 25)
_DELIVERY_TIMEOUT = 10
_MAX_PAGE = 200


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: List[Literal["read", "write"]] = ["read"]


class WebhookIn(BaseModel):
    url: str = Field(max_length=500)
    events: List[str] = Field(min_length=1)
    description: Optional[str] = Field(default="", max_length=120)


class EstablishmentIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=200)
    type: Literal["bar", "restaurant", "caviste", "hotel", "epicerie", "autre"] = "autre"
    siret: Optional[str] = ""
    address: Optional[str] = ""
    city: Optional[str] = ""
    postal_code: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    tags: List[str] = []
    external_id: Optional[str] = Field(default=None, max_length=100)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def is_public_https_url(url: str, resolver=socket.getaddrinfo) -> bool:
    """Refuse http, les identifiants dans l'URL et toute adresse privée ou locale (SSRF)."""
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        return False
    try:
        infos = resolver(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            return False
    return bool(infos)


_EST_FIELDS = {"_id": 0, "id": 1, "name": 1, "type": 1, "siret": 1, "siren": 1, "address": 1, "city": 1,
               "postal_code": 1, "phone": 1, "email": 1, "tags": 1, "custom_fields": 1, "external_id": 1,
               "created_at": 1, "updated_at": 1, "active": 1}


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, db_raw, get_current_user, now_iso, audit_log, set_current_org,
    client_ip, rl_check, rl_record, http_post (optionnel, pour les tests)."""
    router = APIRouter()
    db, db_raw = deps.db, deps.db_raw

    def _require_manager(user):
        if user["role"] != "manager" or user.get("api_key_id"):
            raise HTTPException(403, "Manager only")

    # ---------------- Authentification par clé ----------------
    async def api_user(request: Request, authorization: Optional[str] = Header(None),
                       x_api_key: Optional[str] = Header(None)):
        raw = x_api_key or ""
        if not raw and authorization and authorization.startswith("Bearer "):
            raw = authorization.split(" ", 1)[1]
        if not raw.startswith(_KEY_PREFIX):
            raise HTTPException(401, "Clé d'API manquante ou invalide")
        key = await db_raw.api_keys.find_one({"hash": hash_key(raw), "revoked_at": None}, {"_id": 0})
        if not key:
            raise HTTPException(401, "Clé d'API manquante ou invalide")
        allowed, retry = deps.rl_check("api_v1", f"key:{key['id']}", 600, 15)
        if not allowed:
            raise HTTPException(429, "Limite de requêtes atteinte", headers={"Retry-After": str(retry)})
        deps.rl_record("api_v1", f"key:{key['id']}")
        deps.set_current_org(key["org_id"])
        now = time.time()
        if now - key.get("last_used_ts", 0) > 60:  # écriture au plus une fois par minute
            await db_raw.api_keys.update_one({"id": key["id"]}, {"$set": {"last_used_at": deps.now_iso(),
                                                                         "last_used_ts": now}})
        return {"id": f"api:{key['id']}", "role": "manager", "org_id": key["org_id"],
                "api_key_id": key["id"], "scopes": key.get("scopes") or ["read"], "name": key["name"]}

    def _need(user, scope):
        if scope not in user["scopes"]:
            raise HTTPException(403, f"Portée « {scope} » requise")

    # ---------------- Gestion des clés ----------------
    @router.get("/api-keys")
    async def list_keys(user=Depends(deps.get_current_user)):
        _require_manager(user)
        return await db.api_keys.find({}, {"_id": 0, "hash": 0, "last_used_ts": 0}).sort("created_at", -1).to_list(100)

    @router.post("/api-keys")
    async def create_key(data: ApiKeyIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        if await db.api_keys.count_documents({"revoked_at": None}) >= 20:
            raise HTTPException(422, "20 clés actives maximum")
        raw = _KEY_PREFIX + secrets.token_urlsafe(32)
        doc = {"id": str(uuid.uuid4()), "org_id": user["org_id"], "name": data.name,
               "scopes": sorted(set(data.scopes)), "prefix": raw[:12], "hash": hash_key(raw),
               "created_by": user["id"], "created_at": deps.now_iso(), "revoked_at": None, "last_used_at": None}
        await db.api_keys.insert_one(dict(doc))
        await deps.audit_log(user["id"], "api_key_create", {"id": doc["id"], "scopes": doc["scopes"]})
        out = {k: v for k, v in doc.items() if k not in ("hash", "_id")}
        out["key"] = raw  # affichée une seule fois
        return out

    @router.delete("/api-keys/{kid}")
    async def revoke_key(kid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        res = await db.api_keys.update_one({"id": kid, "revoked_at": None}, {"$set": {"revoked_at": deps.now_iso()}})
        if res.matched_count == 0:
            raise HTTPException(404, "Clé introuvable")
        await deps.audit_log(user["id"], "api_key_revoke", {"id": kid})
        return {"ok": True}

    # ---------------- API v1 ----------------
    async def _page(coll, q: dict, proj: dict, limit: int, after: Optional[str], sort_field: str = "id"):
        limit = max(1, min(limit, _MAX_PAGE))
        if after:
            q = {**q, "id": {"$gt": after}}
        items = await coll.find(q, proj).sort("id", 1).to_list(limit + 1)
        nxt = items[limit - 1]["id"] if len(items) > limit else None
        return {"data": items[:limit], "next": nxt}

    @router.get("/v1/establishments")
    async def v1_establishments(updated_since: Optional[str] = None, limit: int = 100, after: Optional[str] = None,
                                user=Depends(api_user)):
        q = {"updated_at": {"$gte": updated_since}} if updated_since else {}
        return await _page(db.establishments, q, _EST_FIELDS, limit, after)

    @router.get("/v1/establishments/{eid}")
    async def v1_establishment(eid: str, user=Depends(api_user)):
        e = await db.establishments.find_one({"id": eid}, _EST_FIELDS)
        if not e:
            raise HTTPException(404, "Introuvable")
        return e

    @router.post("/v1/establishments")
    async def v1_create_establishment(data: EstablishmentIn, user=Depends(api_user)):
        _need(user, "write")
        if data.external_id:
            existing = await db.establishments.find_one({"external_id": data.external_id}, _EST_FIELDS)
            if existing:
                return existing  # idempotent
        now = deps.now_iso()
        doc = {"id": str(uuid.uuid4()), "org_id": user["org_id"], **data.model_dump(), "active": True,
               "owner_id": user["id"], "source": "api", "created_at": now, "updated_at": now}
        await db.establishments.insert_one(dict(doc))
        await emit_event(user["org_id"], "establishment.created", {k: doc.get(k) for k in _EST_FIELDS if k != "_id"})
        return {k: doc.get(k) for k in _EST_FIELDS if k != "_id"}

    @router.get("/v1/orders")
    async def v1_orders(since: Optional[str] = None, limit: int = 100, after: Optional[str] = None,
                        user=Depends(api_user)):
        q = {"created_at": {"$gte": since}} if since else {}
        proj = {"_id": 0, "id": 1, "client_id": 1, "client_name": 1, "lines": 1, "total": 1, "status": 1,
                "payment_status": 1, "created_at": 1, "paid_at": 1}
        return await _page(db.orders, q, proj, limit, after)

    @router.get("/v1/documents")
    async def v1_documents(doc_type: Optional[str] = None, since: Optional[str] = None, limit: int = 100,
                           after: Optional[str] = None, user=Depends(api_user)):
        q: dict = {"status": {"$ne": "brouillon"}}
        if doc_type:
            q["doc_type"] = doc_type
        if since:
            q["emitted_at"] = {"$gte": since}
        proj = {"_id": 0, "id": 1, "doc_type": 1, "number": 1, "status": 1, "client_id": 1, "client_snapshot.name": 1,
                "lines": 1, "total_ht": 1, "total_ttc": 1, "tva_breakdown": 1, "emitted_at": 1, "due_date": 1,
                "payment_schedule": 1}
        return await _page(db.business_documents, q, proj, limit, after)

    @router.get("/v1/products")
    async def v1_products(limit: int = 200, after: Optional[str] = None, user=Depends(api_user)):
        proj = {"_id": 0, "id": 1, "name": 1, "sku": 1, "category": 1, "price": 1, "unit": 1, "tva_rate": 1,
                "active": 1, "custom_fields": 1}
        return await _page(db.products, {}, proj, limit, after)

    # ---------------- Webhooks ----------------
    async def _post(url: str, body: bytes, headers: dict) -> int:
        if getattr(deps, "http_post", None):
            return await deps.http_post(url, body, headers)
        async with httpx.AsyncClient(timeout=_DELIVERY_TIMEOUT, follow_redirects=False) as client:
            r = await client.post(url, content=body, headers=headers)
            return r.status_code

    async def _deliver(hook: dict, event: str, payload: dict, delivery_id: str, delays=_RETRY_DELAYS):
        body = json.dumps({"id": delivery_id, "event": event, "created_at": deps.now_iso(), "data": payload},
                          default=str, ensure_ascii=False).encode()
        attempts = []
        resolver = getattr(deps, "resolver", socket.getaddrinfo)
        if not await asyncio.to_thread(is_public_https_url, hook["url"], resolver):
            # Re-vérifié à chaque envoi : un nom DNS peut changer d'adresse.
            delays, attempts = (), [{"at": deps.now_iso(), "error": "URL non publique, envoi bloqué"}]
        for i, delay in enumerate(((0,) + tuple(delays)) if not attempts else ()):
            if delay:
                await asyncio.sleep(delay)
            ts = str(int(time.time()))
            headers = {"Content-Type": "application/json", "User-Agent": "BEVID-Webhooks/1",
                       "X-Bevid-Event": event, "X-Bevid-Delivery": delivery_id, "X-Bevid-Timestamp": ts,
                       "X-Bevid-Signature": sign(hook["secret"], ts, body)}
            try:
                status = await _post(hook["url"], body, headers)
                attempts.append({"at": deps.now_iso(), "status": status})
                if 200 <= status < 300:
                    break
            except Exception as e:  # noqa: BLE001
                attempts.append({"at": deps.now_iso(), "error": str(e)[:200]})
        ok = bool(attempts) and 200 <= (attempts[-1].get("status") or 0) < 300
        await db_raw.webhook_deliveries.update_one({"id": delivery_id}, {"$set": {
            "status": "delivered" if ok else "failed", "attempts": attempts, "finished_at": deps.now_iso()}})
        await db_raw.webhook_endpoints.update_one({"id": hook["id"]}, {
            "$set": {"last_status": "delivered" if ok else "failed", "last_delivery_at": deps.now_iso()},
            "$inc": {"failures": 0 if ok else 1}})
        return ok

    async def emit_event(org_id: str, event: str, payload: dict, wait: bool = False):
        """Publie un événement aux webhooks abonnés de l'organisation. Ne lève jamais."""
        try:
            hooks = await db_raw.webhook_endpoints.find(
                {"org_id": org_id, "active": True, "events": event}, {"_id": 0}).to_list(50)
            tasks = []
            for hook in hooks:
                did = uuid.uuid4().hex
                await db_raw.webhook_deliveries.insert_one({
                    "id": did, "org_id": org_id, "webhook_id": hook["id"], "event": event,
                    "status": "pending", "created_at": deps.now_iso()})
                coro = _deliver(hook, event, payload, did)
                tasks.append(coro if wait else asyncio.create_task(coro))
            if wait:
                return await asyncio.gather(*tasks)
        except Exception:  # noqa: BLE001
            logger.exception("webhook emit %s failed", event)

    router.emit_event = emit_event
    router.deliver = _deliver

    @router.get("/webhooks")
    async def list_webhooks(user=Depends(deps.get_current_user)):
        _require_manager(user)
        hooks = await db.webhook_endpoints.find({"active": True}, {"_id": 0}).to_list(50)
        for h in hooks:
            h["secret"] = h["secret"][:6] + "…"
        return hooks

    @router.post("/webhooks")
    async def create_webhook(data: WebhookIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        bad = [e for e in data.events if e not in EVENTS]
        if bad:
            raise HTTPException(422, f"Événements inconnus : {bad}. Valeurs : {list(EVENTS)}")
        resolver = getattr(deps, "resolver", socket.getaddrinfo)
        if not is_public_https_url(data.url, resolver):
            raise HTTPException(422, "URL https publique requise")
        if await db.webhook_endpoints.count_documents({"active": True}) >= 10:
            raise HTTPException(422, "10 webhooks actifs maximum")
        doc = {"id": str(uuid.uuid4()), "org_id": user["org_id"], "url": data.url,
               "events": sorted(set(data.events)), "description": data.description,
               "secret": "whsec_" + secrets.token_urlsafe(24), "active": True, "failures": 0,
               "created_by": user["id"], "created_at": deps.now_iso()}
        await db.webhook_endpoints.insert_one(dict(doc))
        await deps.audit_log(user["id"], "webhook_create", {"id": doc["id"], "events": doc["events"]})
        doc.pop("_id", None)
        return doc  # secret complet affiché une seule fois

    @router.delete("/webhooks/{wid}")
    async def delete_webhook(wid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        res = await db.webhook_endpoints.update_one({"id": wid}, {"$set": {"active": False}})
        if res.matched_count == 0:
            raise HTTPException(404, "Webhook introuvable")
        return {"ok": True}

    @router.post("/webhooks/{wid}/test")
    async def test_webhook(wid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        hook = await db.webhook_endpoints.find_one({"id": wid, "active": True}, {"_id": 0})
        if not hook:
            raise HTTPException(404, "Webhook introuvable")
        did = uuid.uuid4().hex
        await db_raw.webhook_deliveries.insert_one({"id": did, "org_id": hook["org_id"], "webhook_id": wid,
                                                    "event": "ping", "status": "pending",
                                                    "created_at": deps.now_iso()})
        ok = await _deliver(hook, "ping", {"message": "Test BEVID"}, did, delays=())
        return {"ok": ok, "delivery_id": did}

    @router.get("/webhooks/{wid}/deliveries")
    async def list_deliveries(wid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        return await db.webhook_deliveries.find({"webhook_id": wid}, {"_id": 0}).sort("created_at", -1).to_list(100)

    return router
