def test_app_imports_and_aged_balance_route(make_client, raw_db, run):
    c = make_client("manager")
    org = c.user["org_id"]
    run(raw_db.orders.insert_one({"id": "o1", "org_id": org, "client_id": "e1", "client_name": "Bar",
                                  "total": 120.0, "payment_status": "pending", "status": "valide",
                                  "created_at": "2026-01-01T10:00:00+00:00"}))
    r = c.get("/api/payments/aged-balance")
    assert r.status_code == 200, r.text
    assert r.json()["totals"]["total"] == 120.0
    assert r.json()["totals"]["d90_plus"] == 120.0


def test_suite_indexes_create(run):
    import server
    run(server._suite_indexes())
    info = run(server.db_raw.api_keys.index_information())
    assert any(v.get("unique") for v in info.values())
