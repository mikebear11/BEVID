"""Tests purs (sans FastAPI/DB) de la balance âgée des créances."""

from datetime import date, timedelta

from analytics.aged_balance import bucket_for, compute_aged_balance, remaining_due, to_csv_rows

TODAY = date(2026, 11, 28)


def _order(cid, days_ago, total, **extra):
    o = {"client_id": cid, "created_at": (TODAY - timedelta(days=days_ago)).isoformat() + "T10:00:00+00:00",
         "total": total, "payment_status": "pending", "status": "valide"}
    o.update(extra)
    return o


def test_bucket_boundaries():
    assert bucket_for(-5) == "not_due"
    assert bucket_for(0) == "not_due"
    assert bucket_for(1) == "d1_30"
    assert bucket_for(30) == "d1_30"
    assert bucket_for(31) == "d31_60"
    assert bucket_for(60) == "d31_60"
    assert bucket_for(61) == "d61_90"
    assert bucket_for(90) == "d61_90"
    assert bucket_for(91) == "d90_plus"


def test_lateness_counts_from_due_date_not_order_date():
    # Commande d'il y a 40 jours, client à 45 jours : pas encore échue.
    clients = {"A": {"name": "Bar A", "payment_terms_days": 45}}
    r = compute_aged_balance([_order("A", 40, 100)], clients, 30, TODAY)
    assert r["totals"]["not_due"] == 100
    assert r["totals"]["d1_30"] == 0
    # Même commande, délai par défaut 30 j : 10 jours de retard.
    r = compute_aged_balance([_order("A", 40, 100)], {"A": {"name": "Bar A"}}, 30, TODAY)
    assert r["totals"]["d1_30"] == 100
    assert r["clients"][0]["oldest_overdue_days"] == 10


def test_excluded_orders_and_partial_payment():
    orders = [
        _order("A", 100, 50, payment_status="paid"),
        _order("A", 100, 60, payment_status="refunded"),
        _order("A", 100, 70, status="annule"),
        _order("A", 100, 200, payment_status="partial", paid_amount=150),
    ]
    assert remaining_due(orders[3]) == 50
    r = compute_aged_balance(orders, {"A": {"name": "Bar A"}}, 30, TODAY)
    assert r["totals"]["total"] == 50
    assert r["totals"]["d61_90"] == 50
    assert r["clients"][0]["open_orders"] == 1


def test_fully_paid_partial_is_ignored():
    o = _order("A", 10, 100, payment_status="partial", paid_amount=100)
    r = compute_aged_balance([o], {}, 30, TODAY)
    assert r["clients"] == []
    assert r["totals"]["total"] == 0


def test_totals_sorting_and_skipped():
    clients = {"A": {"name": "Bar A"}, "B": {"name": "Cave B"}}
    orders = [
        _order("A", 10, 300),             # non échu
        _order("B", 200, 80),             # +90 j
        _order("B", 50, 20),              # 1-30 j
        {"client_id": "B", "total": 999, "payment_status": "pending", "created_at": "pas une date"},
    ]
    r = compute_aged_balance(orders, clients, 30, TODAY)
    assert r["skipped_orders"] == 1
    assert r["totals"]["total"] == 400
    assert r["totals"]["overdue"] == 100
    # B a du retard : en tête malgré un encours total plus faible.
    assert [c["client_id"] for c in r["clients"]] == ["B", "A"]
    b = r["clients"][0]
    assert b["d90_plus"] == 80 and b["d1_30"] == 20 and b["overdue"] == 100


def test_unknown_client_falls_back_on_order_name():
    r = compute_aged_balance([_order("Z", 5, 10, client_name="Hôtel Z")], {}, 30, TODAY)
    assert r["clients"][0]["name"] == "Hôtel Z"


def test_csv_rows_have_header_and_total():
    r = compute_aged_balance([_order("A", 70, 12.5)], {"A": {"name": "Bar A"}}, 30, TODAY)
    rows = to_csv_rows(r)
    assert rows[0][0] == "Client" and rows[0][-2] == "Total dû"
    assert rows[1][0] == "Bar A" and rows[1][-2] == "12.50"
    assert rows[-1][0] == "TOTAL"
