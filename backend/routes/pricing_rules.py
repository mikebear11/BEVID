"""Promotions et frais de port.

Promotions (collection `promotions`)
  - kind = percent        remise en % sur les lignes éligibles
  - kind = amount         remise en € répartie en % sur les lignes éligibles
  - kind = buy_x_get_y    « 10 achetés, 1 offert » : ligne gratuite ajoutée
  - kind = free_shipping  frais de port offerts
  Une promotion sans code s'applique d'elle-même ; une promotion à code ne
  s'applique que si le code est saisi. Règle de cumul : une seule remise
  (la plus forte, en euros) parmi percent/amount ; buy_x_get_y et
  free_shipping se cumulent avec elle.

Frais de port (réglage de l'organisation)
  - forfait HT, franco à partir d'un montant HT, taux de TVA.

Routes
  - GET/POST /api/promotions, PATCH/DELETE /api/promotions/{pid}
  - GET/PUT  /api/pricing/shipping
  - POST     /api/pricing/quote                 calcul sans rien enregistrer
  - POST     /api/documents/{did}/apply-pricing applique au brouillon

Les remises ne créent jamais de ligne négative (refusée à l'émission) : elles
passent par `discount_pct` de chaque ligne, cumulé avec la remise d'origine.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

PromoKind = Literal["percent", "amount", "buy_x_get_y", "free_shipping"]
SHIPPING_DEFAULTS = {"enabled": False, "flat_fee_ht": 0.0, "free_above_ht": None, "tva_rate": 20.0,
                     "label": "Frais de port"}


class PromotionIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=80)
    code: Optional[str] = Field(default=None, max_length=30)
    kind: PromoKind
    value: float = Field(default=0, ge=0)
    min_order_ht: float = Field(default=0, ge=0)
    product_ids: List[str] = []
    buy_qty: Optional[int] = Field(default=None, ge=1)
    free_qty: Optional[int] = Field(default=None, ge=1)
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None
    max_uses: Optional[int] = Field(default=None, ge=1)
    active: bool = True


class PromotionPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    value: Optional[float] = Field(default=None, ge=0)
    min_order_ht: Optional[float] = Field(default=None, ge=0)
    product_ids: Optional[List[str]] = None
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None
    max_uses: Optional[int] = Field(default=None, ge=1)
    active: Optional[bool] = None


class ShippingIn(BaseModel):
    enabled: bool = True
    flat_fee_ht: float = Field(default=0, ge=0)
    free_above_ht: Optional[float] = Field(default=None, ge=0)
    tva_rate: float = Field(default=20.0, ge=0, le=100)
    label: str = Field(default="Frais de port", min_length=1, max_length=60)


class QuoteLine(BaseModel):
    model_config = ConfigDict(extra="allow")
    product_id: Optional[str] = None
    designation: str = ""
    quantity: float = 1.0
    unit_price: float = 0.0
    discount_pct: float = 0.0
    tva_rate: float = 20.0
    is_deposit: bool = False


class QuoteIn(BaseModel):
    lines: List[QuoteLine]
    promo_code: Optional[str] = None


class ApplyIn(BaseModel):
    promo_code: Optional[str] = None
    shipping: bool = True


def _line_ht(line: dict) -> float:
    raw = float(line.get("quantity") or 0) * float(line.get("unit_price") or 0)
    d = float(line.get("discount_pct") or 0)
    return round(raw * (1 - d / 100.0), 2)


def _is_live(p: dict, now_iso: str) -> bool:
    if not p.get("active"):
        return False
    if p.get("starts_at") and now_iso < p["starts_at"]:
        return False
    if p.get("ends_at") and now_iso[:10] > p["ends_at"][:10]:
        return False
    if p.get("max_uses") and p.get("uses", 0) >= p["max_uses"]:
        return False
    return True


def compute_pricing(lines: List[dict], promotions: List[dict], shipping: dict,
                    promo_code: Optional[str], now_iso: str, with_shipping: bool = True) -> dict:
    """Fonction pure : renvoie les lignes ajustées et le détail des promotions.

    Les lignes produites portent `pricing_auto=True` quand elles sont ajoutées
    (ligne offerte, frais de port) et `base_discount_pct` quand leur remise a
    été modifiée, ce qui permet de recalculer sans cumuler deux fois.
    """
    code = (promo_code or "").strip().upper() or None
    # Repartir des lignes d'origine.
    base = []
    for line in lines:
        if line.get("pricing_auto"):
            continue
        l2 = dict(line)
        if "base_discount_pct" in l2:
            l2["discount_pct"] = l2.pop("base_discount_pct")
        l2.pop("promotion_id", None)
        base.append(l2)
    goods = [l for l in base if not l.get("is_deposit")]
    goods_ht = round(sum(_line_ht(l) for l in goods), 2)

    live = [p for p in promotions if _is_live(p, now_iso)]
    candidates = [p for p in live if not p.get("code") or (code and p["code"] == code)]
    unknown_code = bool(code) and not any(p.get("code") == code for p in live)

    def eligible(p):
        ids = set(p.get("product_ids") or [])
        return [l for l in goods if not ids or l.get("product_id") in ids]

    applied, discount_ht = [], 0.0
    # 1) Une seule remise (la plus forte en euros).
    best, best_amount = None, 0.0
    for p in candidates:
        if p["kind"] not in ("percent", "amount") or goods_ht < (p.get("min_order_ht") or 0):
            continue
        el_ht = sum(_line_ht(l) for l in eligible(p))
        if el_ht <= 0:
            continue
        amount = el_ht * min(p["value"], 100) / 100 if p["kind"] == "percent" else min(p["value"], el_ht)
        if amount > best_amount:
            best, best_amount = p, amount
    if best:
        el = eligible(best)
        el_ht = sum(_line_ht(l) for l in el)
        pct = min(best["value"], 100) if best["kind"] == "percent" else best_amount / el_ht * 100
        for l in el:
            orig = float(l.get("discount_pct") or 0)
            l["base_discount_pct"] = orig
            l["discount_pct"] = round(100 - (100 - orig) * (100 - pct) / 100, 4)
            l["promotion_id"] = best["id"]
        new_ht = round(sum(_line_ht(l) for l in goods), 2)
        discount_ht = round(goods_ht - new_ht, 2)
        applied.append({"id": best["id"], "name": best["name"], "kind": best["kind"], "discount_ht": discount_ht})

    extra = []
    # 2) Lignes offertes.
    for p in candidates:
        if p["kind"] != "buy_x_get_y" or not p.get("buy_qty") or not p.get("free_qty"):
            continue
        if goods_ht < (p.get("min_order_ht") or 0):
            continue
        given = 0
        for l in eligible(p):
            n = int(float(l.get("quantity") or 0) // p["buy_qty"]) * p["free_qty"]
            if n > 0:
                given += n
                extra.append({
                    "id": uuid.uuid4().hex, "product_id": l.get("product_id"), "sku": l.get("sku", ""),
                    "designation": f"{l.get('designation', '')} (offert)", "quantity": n,
                    "unit": l.get("unit", ""), "unit_price": 0.0, "discount_pct": 0.0,
                    "tva_rate": l.get("tva_rate", 20.0), "lot_number": l.get("lot_number", ""),
                    "is_deposit": False, "pricing_auto": True, "promotion_id": p["id"],
                })
        if given:
            applied.append({"id": p["id"], "name": p["name"], "kind": p["kind"], "free_units": given})

    # 3) Frais de port.
    shipping_line = None
    goods_after = round(sum(_line_ht(l) for l in goods), 2)
    if with_shipping and shipping.get("enabled") and shipping.get("flat_fee_ht", 0) > 0:
        free_ship = next((p for p in candidates if p["kind"] == "free_shipping"
                          and goods_after >= (p.get("min_order_ht") or 0)), None)
        franco = shipping.get("free_above_ht")
        fee = shipping["flat_fee_ht"]
        if free_ship:
            applied.append({"id": free_ship["id"], "name": free_ship["name"], "kind": "free_shipping",
                            "discount_ht": fee})
        elif not (franco is not None and goods_after >= franco):
            shipping_line = {
                "id": uuid.uuid4().hex, "designation": shipping.get("label") or "Frais de port",
                "quantity": 1, "unit": "", "unit_price": round(fee, 2), "discount_pct": 0.0,
                "tva_rate": shipping.get("tva_rate", 20.0), "is_deposit": False, "is_service": True,
                "pricing_auto": True,
            }
            extra.append(shipping_line)

    out_lines = base + extra
    for l in out_lines:
        l["line_total_ht"] = _line_ht(l)
    return {
        "lines": out_lines,
        "applied_promotions": applied,
        "discount_ht": discount_ht,
        "shipping_ht": shipping_line["unit_price"] if shipping_line else 0.0,
        "unknown_code": unknown_code,
        "franco_remaining_ht": (round(shipping["free_above_ht"] - goods_after, 2)
                                if shipping_line and shipping.get("free_above_ht") else None),
    }


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, get_current_user, now_iso, audit_log, compute_totals."""
    router = APIRouter()
    db = deps.db

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    async def _shipping() -> dict:
        s = await db.org_settings.find_one({"id": "shipping"}, {"_id": 0}) or {}
        return {**SHIPPING_DEFAULTS, **(s.get("value") or {})}

    async def _promotions() -> List[dict]:
        return await db.promotions.find({"active": True}, {"_id": 0}).to_list(500)

    @router.get("/promotions")
    async def list_promotions(user=Depends(deps.get_current_user)):
        return await db.promotions.find({}, {"_id": 0}).sort("created_at", -1).to_list(500)

    @router.post("/promotions")
    async def create_promotion(data: PromotionIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        code = (data.code or "").strip().upper() or None
        if data.kind in ("percent",) and not 0 < data.value <= 100:
            raise HTTPException(422, "Pourcentage entre 0 et 100")
        if data.kind == "amount" and data.value <= 0:
            raise HTTPException(422, "Montant de remise requis")
        if data.kind == "buy_x_get_y" and not (data.buy_qty and data.free_qty):
            raise HTTPException(422, "Quantités achetée et offerte requises")
        if code and await db.promotions.find_one({"code": code, "active": True}, {"_id": 0, "id": 1}):
            raise HTTPException(409, "Ce code est déjà utilisé par une promotion active")
        doc = {"id": str(uuid.uuid4()), "org_id": user["org_id"], **data.model_dump(), "code": code,
               "uses": 0, "created_by": user["id"], "created_at": deps.now_iso()}
        await db.promotions.insert_one(dict(doc))
        await deps.audit_log(user["id"], "promotion_create", {"id": doc["id"], "kind": data.kind})
        doc.pop("_id", None)
        return doc

    @router.patch("/promotions/{pid}")
    async def update_promotion(pid: str, data: PromotionPatch, user=Depends(deps.get_current_user)):
        _require_manager(user)
        upd = data.model_dump(exclude_unset=True)
        if upd:
            await db.promotions.update_one({"id": pid}, {"$set": upd})
        p = await db.promotions.find_one({"id": pid}, {"_id": 0})
        if not p:
            raise HTTPException(404, "Promotion introuvable")
        return p

    @router.delete("/promotions/{pid}")
    async def delete_promotion(pid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        res = await db.promotions.update_one({"id": pid}, {"$set": {"active": False}})
        if res.matched_count == 0:
            raise HTTPException(404, "Promotion introuvable")
        return {"ok": True}

    @router.get("/pricing/shipping")
    async def get_shipping(user=Depends(deps.get_current_user)):
        return await _shipping()

    @router.put("/pricing/shipping")
    async def set_shipping(data: ShippingIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        await db.org_settings.update_one({"id": "shipping"},
                                         {"$set": {"id": "shipping", "value": data.model_dump(),
                                                   "org_id": user["org_id"], "updated_at": deps.now_iso()}},
                                         upsert=True)
        return await _shipping()

    @router.post("/pricing/quote")
    async def quote(data: QuoteIn, user=Depends(deps.get_current_user)):
        lines = [l.model_dump() for l in data.lines]
        r = compute_pricing(lines, await _promotions(), await _shipping(), data.promo_code,
                            datetime.now(timezone.utc).isoformat())
        r.update(deps.compute_totals(r["lines"]))
        return r

    @router.post("/documents/{did}/apply-pricing")
    async def apply_pricing(did: str, data: ApplyIn, user=Depends(deps.get_current_user)):
        doc = await db.business_documents.find_one({"id": did}, {"_id": 0})
        if not doc or (user["role"] != "manager" and doc.get("owner_id") != user["id"]):
            raise HTTPException(404, "Document introuvable")
        if doc.get("status") != "brouillon":
            raise HTTPException(409, "Seul un brouillon peut être modifié")
        r = compute_pricing(doc.get("lines") or [], await _promotions(), await _shipping(),
                            data.promo_code, datetime.now(timezone.utc).isoformat(), data.shipping)
        if r["unknown_code"]:
            raise HTTPException(422, "Code promotion inconnu, expiré ou épuisé")
        new_ids = {p["id"] for p in r["applied_promotions"]}
        old_ids = set(doc.get("applied_promotion_ids") or [])
        for pid in new_ids - old_ids:
            await db.promotions.update_one({"id": pid}, {"$inc": {"uses": 1}})
        for pid in old_ids - new_ids:
            await db.promotions.update_one({"id": pid, "uses": {"$gt": 0}}, {"$inc": {"uses": -1}})
        totals = deps.compute_totals(r["lines"])
        await db.business_documents.update_one({"id": did}, {"$set": {
            "lines": r["lines"], "applied_promotion_ids": sorted(new_ids),
            "applied_promotions": r["applied_promotions"], "updated_at": deps.now_iso(), **totals,
        }})
        await deps.audit_log(user["id"], "document_apply_pricing", {"id": did, "promotions": sorted(new_ids)})
        return await db.business_documents.find_one({"id": did}, {"_id": 0})

    return router
