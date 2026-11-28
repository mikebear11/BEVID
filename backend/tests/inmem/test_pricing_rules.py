"""Promotions et frais de port."""
import pytest

import server
from routes.pricing_rules import compute_pricing

NOW = "2026-11-28T12:00:00+00:00"
SHIP = {"enabled": True, "flat_fee_ht": 15.0, "free_above_ht": 300.0, "tva_rate": 20.0, "label": "Frais de port"}


def _lines():
    return [
        {"product_id": "ipa", "designation": "IPA 24x33", "quantity": 10, "unit_price": 20.0, "tva_rate": 20},
        {"product_id": "blonde", "designation": "Blonde fût 30L", "quantity": 1, "unit_price": 80.0,
         "discount_pct": 10, "tva_rate": 20},
        {"designation": "Consigne fût", "quantity": 1, "unit_price": 30.0, "is_deposit": True, "tva_rate": 0},
    ]


def _promo(**kw):
    p = {"id": kw.get("id", kw["kind"]), "name": kw.get("name", kw["kind"]), "active": True, "uses": 0,
         "value": 0, "min_order_ht": 0, "product_ids": [], "code": None}
    p.update(kw)
    return p


def test_shipping_and_franco():
    r = compute_pricing(_lines(), [], SHIP, None, NOW)
    # 200 + 72 = 272 HT < 300 : frais de port facturés, consigne hors franco.
    assert r["shipping_ht"] == 15.0 and r["franco_remaining_ht"] == 28.0
    big = _lines()
    big[0]["quantity"] = 12
    assert compute_pricing(big, [], SHIP, None, NOW)["shipping_ht"] == 0.0


def test_best_single_discount_and_no_negative_lines():
    promos = [_promo(kind="percent", id="p5", value=5), _promo(kind="amount", id="a30", value=30)]
    r = compute_pricing(_lines(), promos, SHIP, None, NOW)
    assert [p["id"] for p in r["applied_promotions"]] == ["a30"]
    assert r["discount_ht"] == pytest.approx(30, abs=0.02)
    assert all(l["unit_price"] >= 0 for l in r["lines"])
    deposit = next(l for l in r["lines"] if l.get("is_deposit"))
    assert not deposit.get("discount_pct") and deposit["line_total_ht"] == 30.0


def test_recompute_is_idempotent():
    promos = [_promo(kind="percent", id="p10", value=10)]
    once = compute_pricing(_lines(), promos, SHIP, None, NOW)
    twice = compute_pricing(once["lines"], promos, SHIP, None, NOW)
    assert [l["line_total_ht"] for l in once["lines"]] == [l["line_total_ht"] for l in twice["lines"]]
    # La remise d'origine (10 %) est cumulée, pas écrasée : 1 - 0.9*0.9 = 19 %.
    blonde = next(l for l in twice["lines"] if l.get("product_id") == "blonde")
    assert blonde["discount_pct"] == pytest.approx(19) and blonde["base_discount_pct"] == 10
    # Sans promotion, on revient aux lignes d'origine.
    back = compute_pricing(twice["lines"], [], {"enabled": False}, None, NOW)
    assert next(l for l in back["lines"] if l.get("product_id") == "blonde")["discount_pct"] == 10
    assert len(back["lines"]) == 3


def test_codes_dates_and_free_goods():
    promos = [
        _promo(kind="percent", id="code", value=50, code="BAR50"),
        _promo(kind="percent", id="expired", value=80, ends_at="2026-01-01"),
        _promo(kind="buy_x_get_y", id="10p1", buy_qty=10, free_qty=1, product_ids=["ipa"]),
        _promo(kind="free_shipping", id="ship", min_order_ht=100),
    ]
    r = compute_pricing(_lines(), promos, SHIP, None, NOW)
    kinds = {p["id"] for p in r["applied_promotions"]}
    assert kinds == {"10p1", "ship"} and r["shipping_ht"] == 0
    free = [l for l in r["lines"] if l.get("pricing_auto") and l["unit_price"] == 0]
    assert free[0]["quantity"] == 1 and "offert" in free[0]["designation"]
    with_code = compute_pricing(_lines(), promos, SHIP, "bar50", NOW)
    assert "code" in {p["id"] for p in with_code["applied_promotions"]}
    assert compute_pricing(_lines(), promos, SHIP, "FAUX", NOW)["unknown_code"] is True


def test_api_apply_to_draft(make_client, run):
    c = make_client()
    org = c.user["org_id"]
    assert c.put("/api/pricing/shipping", json={"flat_fee_ht": 12, "free_above_ht": 500}).status_code == 200
    p = c.post("/api/promotions", json={"name": "Fête de la bière", "kind": "percent", "value": 10,
                                        "code": "fete10", "max_uses": 1})
    assert p.status_code == 200 and p.json()["code"] == "FETE10"
    assert c.post("/api/promotions", json={"name": "x", "kind": "percent", "value": 5,
                                           "code": "FETE10"}).status_code == 409
    run(server.db_raw.business_documents.insert_one({
        "id": "d-price", "org_id": org, "owner_id": c.user["id"], "doc_type": "devis", "status": "brouillon",
        "lines": [{"designation": "IPA", "quantity": 10, "unit_price": 20, "tva_rate": 20}],
    }))
    assert c.post("/api/documents/d-price/apply-pricing", json={"promo_code": "NOPE"}).status_code == 422
    r = c.post("/api/documents/d-price/apply-pricing", json={"promo_code": "FETE10"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total_ht"] == 192.0  # 200 - 10 % + 12 de port
    assert d["applied_promotion_ids"] == [p.json()["id"]]
    # Ré-appliquer ne consomme pas une deuxième utilisation.
    c.post("/api/documents/d-price/apply-pricing", json={"promo_code": "FETE10"})
    assert run(server.db_raw.promotions.find_one({"id": p.json()["id"]}))["uses"] == 1
    q = c.post("/api/pricing/quote", json={"lines": [{"designation": "IPA", "quantity": 1, "unit_price": 20}]})
    assert q.status_code == 200 and q.json()["shipping_ht"] == 12.0
    com = make_client("commercial", org_id=org)
    assert com.post("/api/promotions", json={"name": "x", "kind": "percent", "value": 5}).status_code == 403
