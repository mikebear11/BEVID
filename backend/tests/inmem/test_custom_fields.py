"""Champs personnalisés."""
import server


def _est(run, org, eid="e-cf", assigned=None):
    run(server.db_raw.establishments.insert_one({"id": eid, "org_id": org, "name": "Cave Saint-Jean",
                                                 "assigned_to": assigned}))
    return eid


def test_defs_crud_and_validation(make_client):
    c = make_client()
    r = c.post("/api/custom-fields", json={"entity": "establishment", "key": "nb_becs", "label": "Nombre de becs",
                                           "type": "number"})
    assert r.status_code == 200, r.text
    assert c.post("/api/custom-fields", json={"entity": "establishment", "key": "nb_becs",
                                              "label": "Doublon"}).status_code == 409
    assert c.post("/api/custom-fields", json={"entity": "establishment", "key": "Bad Key",
                                              "label": "x"}).status_code == 422
    assert c.post("/api/custom-fields", json={"entity": "establishment", "key": "gamme", "label": "Gamme",
                                              "type": "select"}).status_code == 422
    fid = r.json()["id"]
    assert c.patch(f"/api/custom-fields/{fid}", json={"label": "Becs"}).json()["label"] == "Becs"
    assert c.delete(f"/api/custom-fields/{fid}").status_code == 200
    assert c.get("/api/custom-fields?entity=establishment").json() == []
    assert len(c.get("/api/custom-fields?entity=establishment&include_archived=true").json()) == 1
    com = make_client("commercial", org_id=c.user["org_id"])
    assert com.post("/api/custom-fields", json={"entity": "deal", "key": "x", "label": "x"}).status_code == 403


def test_values_typed_and_isolated(make_client, run):
    c = make_client()
    eid = _est(run, c.user["org_id"])
    for f in ({"key": "nb_becs", "label": "Nombre de becs", "type": "number"},
              {"key": "terrasse", "label": "Terrasse", "type": "boolean"},
              {"key": "gamme", "label": "Gamme", "type": "select", "options": ["Bio", "Craft"]},
              {"key": "ouverture", "label": "Ouverture", "type": "date", "required": True}):
        assert c.post("/api/custom-fields", json={"entity": "establishment", **f}).status_code == 200
    r = c.put(f"/api/custom-fields/values/establishment/{eid}",
              json={"values": {"nb_becs": "4,5", "terrasse": "oui", "gamme": "Bio", "ouverture": "2027-04-01"}})
    assert r.status_code == 200, r.text
    assert r.json()["custom_fields"] == {"nb_becs": 4.5, "terrasse": True, "gamme": "Bio", "ouverture": "2027-04-01"}
    bad = c.put(f"/api/custom-fields/values/establishment/{eid}",
                json={"values": {"gamme": "Rhum", "nb_becs": "beaucoup", "ouverture": ""}})
    assert bad.status_code == 422
    assert len(bad.json()["detail"]["problems"]) == 3
    assert c.put(f"/api/custom-fields/values/establishment/{eid}",
                 json={"values": {"inconnu": 1}}).status_code == 422
    # Vider un champ facultatif le retire.
    r = c.put(f"/api/custom-fields/values/establishment/{eid}", json={"values": {"terrasse": None}})
    assert "terrasse" not in r.json()["custom_fields"]
    got = c.get(f"/api/custom-fields/values/establishment/{eid}").json()["fields"]
    assert {f["key"]: f["value"] for f in got}["gamme"] == "Bio"
    other = make_client()
    assert other.get(f"/api/custom-fields/values/establishment/{eid}").status_code == 404


def test_commercial_limited_to_assigned(make_client, run):
    m = make_client()
    com = make_client("commercial", org_id=m.user["org_id"])
    mine = _est(run, m.user["org_id"], "e-mine", assigned=com.user["id"])
    theirs = _est(run, m.user["org_id"], "e-theirs", assigned="quelqu-un")
    m.post("/api/custom-fields", json={"entity": "establishment", "key": "note", "label": "Note"})
    assert com.put(f"/api/custom-fields/values/establishment/{mine}", json={"values": {"note": "ok"}}).status_code == 200
    assert com.put(f"/api/custom-fields/values/establishment/{theirs}", json={"values": {"note": "x"}}).status_code == 404
