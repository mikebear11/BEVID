from datetime import date

from analytics.dunning import DEFAULT_CONFIG, pick_step, plan, render, validate_steps, values_for

STEPS = DEFAULT_CONFIG["steps"]


def test_pick_step_sends_only_most_advanced_and_never_twice():
    assert pick_step(-5, STEPS, [], 90) is None
    assert pick_step(-3, STEPS, [], 90)["offset_days"] == -3
    assert pick_step(20, STEPS, [], 90)["offset_days"] == 15          # rattrapage : une seule relance
    assert pick_step(20, STEPS, [15], 90) is None                     # déjà envoyée
    assert pick_step(20, STEPS, [30], 90) is None                     # une étape plus avancée est partie
    assert pick_step(31, STEPS, [15], 90)["offset_days"] == 30
    assert pick_step(120, STEPS, [], 90) is None                      # trop ancienne


def test_plan_uses_due_date_terms_partial_and_pause():
    today = date(2026, 12, 1)
    orders = [
        {"id": "o1", "client_id": "c1", "total": 100, "created_at": "2026-10-17T10:00:00+00:00"},  # échue le 16/11 → J+15
        {"id": "o2", "client_id": "c2", "total": 100, "created_at": "2026-10-17T10:00:00+00:00"},  # délai 60 j → J-15
        {"id": "o3", "client_id": "c1", "total": 100, "paid_amount": 99.5, "payment_status": "partial",
         "created_at": "2026-10-17"},                                                               # reste 0,50 < min
        {"id": "o4", "client_id": "c3", "total": 100, "created_at": "2026-10-17"},                 # client suspendu
        {"id": "o5", "client_id": "c1", "total": 80, "payment_status": "paid", "created_at": "2026-10-17"},
    ]
    clients = {"c1": {"name": "Bar"}, "c2": {"payment_terms_days": 60}, "c3": {"dunning_paused": True}}
    items = plan(orders, clients, DEFAULT_CONFIG, 30, today)
    assert [(i["order"]["id"], i["step"]["offset_days"], i["days_from_due"]) for i in items] == [("o1", 15, 15)]
    v = values_for(items[0], "https://x.example/p")
    assert v["montant"] == "100,00 €" and v["echeance"] == "16/11/2026" and v["jours"] == "15"
    assert render("{{client}} doit {{montant}} : {{lien}}", v) == "Bar doit 100,00 € : https://x.example/p"


def test_validate_steps():
    s = validate_steps([{"offset_days": 10, "body": "b"}, {"offset_days": -2, "body": "a"}])
    assert [x["offset_days"] for x in s] == [-2, 10]
    for bad in ([], [{"offset_days": 5, "body": "x"}, {"offset_days": 5, "body": "y"}], [{"offset_days": 5, "body": ""}]):
        try:
            validate_steps(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
