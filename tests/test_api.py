"""Integration, end-to-end and security tests against a real Postgres."""
import uuid

import pytest

from core import db, jobs, scenario
from mr import world

from .conftest import bearer

MANAGER, ANALYST, VIEWER, OTHER = bearer("pub", "rights_manager"), bearer("pub", "analyst"), bearer("pub", "viewer"), bearer("other", "rights_manager")


def test_nothing_works_before_a_catalog_is_loaded(client):
    assert client.get(f"/v1/assets/{uuid.uuid4()}/rights", headers=VIEWER).json()["code"] == "no_catalog" and client.post("/v1/royalties/calculate", headers=ANALYST, json={}).json()["code"] == "no_catalog"


@pytest.fixture(scope="module")
def demo(client):
    results, _ = scenario.run(client, drain=jobs.drain)
    return results


def one(sql, params=(), tenant=None):
    with db.tx(tenant) as c:
        return c.execute(sql, params).fetchone()


def test_demo_journey(demo):
    load = demo["load"]["result"]
    assert load["works"] == 400 and one("SELECT count(*) AS n FROM works")["n"] == 401 and one("SELECT count(*) AS n FROM recordings")["n"] == load["recordings"] + 2
    w = demo["work"]
    assert len(w["writers"]) == 3 and abs(sum(x["share"] for x in w["writers"]) - 1) < 1e-9 and w["claims_created"] == 8 and demo["badwork"]["code"] == "shares_must_sum_to_one"
    assert demo["rec1"]["fingerprint_landmarks"] > 500 and demo["rec2"]["fingerprint_landmarks"] == 0 and one("SELECT advance FROM contracts WHERE id = %s", [demo["rec1"]["contract_id"]])["advance"] == 5000
    r0 = demo["rights0"]
    assert len(r0["recordings"]) == 2 and all(v == [] for v in r0["consistency"].values()) and len(r0["claims"]) == 8
    u = demo["usage"]
    assert u["lines"] == 3065 and u["duplicates"] == 40 and u["matched"] > 2950 and u["unmatched"] == 0 and u["spikes"][0]["territory"] == "DE" and one("SELECT count(*) AS n FROM usage_events WHERE match_status = 'duplicate'")["n"] == 40
    c = demo["clip"]
    assert c["confident"] and c["matches"][0]["isrc"] == world.build()["recordings"][534]["isrc"] and abs(c["matches"][0]["offset_s"] - 9.3) < 0.6
    k0, k1 = demo["calc0"], demo["calc1"]
    assert k0["usage_lines"] == u["matched"] and k0["by_status"].get("hold", 0) == 0 and k0["by_status"]["recouped"] > 0 and k0["entries"] == one("SELECT count(*) AS n FROM royalty_entries WHERE run_id = %s", [k1["run_id"]])["n"] + (k0["entries"] - k1["entries"])
    assert demo["claim"]["consistency_problems"] and demo["claim"]["dispute_id"] and one("SELECT status FROM disputes")["status"] == "open"
    total = lambda k: sum(k["by_status"].get(x, 0) for x in ("payable", "hold", "recouped", "unclaimed"))     # noqa: E731
    assert k1["by_status"]["hold"] > 0 and abs(total(k1) - total(k0)) < 0.5 and k1["by_status"]["payable"] < k0["by_status"]["payable"]        # the hold is money that was payable, not new money
    assert k1["by_territory"]["DE"]["hold"] > 0 and all(v.get("hold", 0) == 0 or t == "DE" for t, v in k1["by_territory"].items())
    assert demo["rights1"]["consistency"]["performance"] and demo["rights1"]["disputes"][0]["status"] == "open" and demo["stmt_writer"]["disputes_touching_this_party"]
    assert demo["stmt_label"]["totals"]["payable"] > 0 and demo["audit"]["chain_valid"] and {"catalog.loaded", "work.registered", "recording.registered", "usage.imported", "fingerprint.matched", "royalties.calculated", "claim.registered", "dispute.opened"} <= {e["action"] for e in demo["audit"]["events"]}


def test_validation(client, demo):
    post = lambda path, body, h=ANALYST: client.post(path, headers=h, json=body)     # noqa: E731
    pub = demo["work"]["publisher_id"]
    assert post("/v1/catalog/works", {"title": "X", "iswc": "T-917000001-3", "duration_s": 100, "writers": [{"name": "A", "share": 1}], "publisher_id": pub}).json()["code"] == "iswc_exists"
    assert post("/v1/catalog/works", {"title": "X", "duration_s": 100, "writers": [{"name": "A", "share": 1}], "publisher_id": str(uuid.uuid4())}).json()["code"] == "publisher_not_found"
    assert post("/v1/catalog/recordings", {"work_id": demo["work"]["work_id"], "isrc": "QZ9170000001", "title": "d", "artist": "d", "artist_id": str(uuid.uuid4()), "label_id": str(uuid.uuid4()), "duration_s": 100}).json()["code"] == "isrc_exists"
    assert post("/v1/catalog/recordings", {"work_id": demo["work"]["work_id"], "isrc": "bad", "title": "d", "artist": "d", "artist_id": str(uuid.uuid4()), "label_id": str(uuid.uuid4()), "duration_s": 100}).status_code == 422
    assert post("/v1/usage/import", {"lines": [{"source": "x", "external_asset": "1", "date": "2026-08-01", "territory": "ZZ", "units": 1, "gross_revenue": 1}]}).json()["code"] == "unknown_territory"
    assert post("/v1/fingerprints/match", {}).json()["code"] == "no_audio" and post("/v1/fingerprints/match", {"synthetic": {"recording_isrc": "QZ9170000002"}}).json()["code"] == "recording_not_found"
    assert post("/v1/rights/claims", {"asset_id": demo["work"]["work_id"], "party_id": pub, "right_type": "master", "territory": "US", "share": 0.5}).json()["code"] == "right_does_not_fit_asset"
    assert post("/v1/rights/claims", {"asset_id": demo["work"]["work_id"], "party_id": pub, "right_type": "performance", "territory": "XX", "share": 0.5}).json()["code"] == "unknown_territory"
    assert client.get(f"/v1/statements/{uuid.uuid4()}", headers=VIEWER).status_code == 404 and client.get(f"/v1/assets/{uuid.uuid4()}/rights", headers=VIEWER).status_code == 404


def test_dispute_lifecycle(client, demo):
    d = demo["claim"]["dispute_id"]
    assert client.post(f"/v1/disputes/{d}/resolve?resolution=second%20publisher%20withdrew%20the%20German%20claim", headers=ANALYST).json()["status"] == "resolved"
    assert client.post(f"/v1/disputes/{d}/resolve?resolution=again", headers=ANALYST).json()["code"] == "already_resolved"
    again = client.post("/v1/royalties/calculate", headers={**ANALYST, "Idempotency-Key": "test:recalc"}, json={}).json()
    assert again["by_status"].get("hold", 0) > 0                                                      # the dispute is closed but the overlapping claim still stands, and claims that do not sum to one are held on their own
    manual = client.post("/v1/disputes", headers=ANALYST, json={"asset_id": demo["work"]["work_id"], "right_type": "mechanical", "reason": "writer share contested by heirs", "evidence": {"letter": "ref 2026-41"}}).json()
    assert manual["status"] == "open" and client.post("/v1/disputes", headers=ANALYST, json={"asset_id": str(uuid.uuid4()), "right_type": "mechanical", "reason": "nothing here"}).status_code == 404


def test_roles(client, demo):
    assert client.get(f"/v1/assets/{demo['work']['work_id']}/rights").status_code == 401 and client.get(f"/v1/assets/{demo['work']['work_id']}/rights", headers=VIEWER).status_code == 200
    for path in ("/v1/catalog/works", "/v1/catalog/recordings", "/v1/usage/import", "/v1/royalties/calculate", "/v1/rights/claims", "/v1/disputes"):
        assert client.post(path, headers=VIEWER, json={}).status_code == 403, path
    assert client.post("/v1/catalog:load", headers=ANALYST, json={}).status_code == 403 and client.get("/v1/audit", headers=ANALYST).status_code == 403 and client.get("/v1/audit", headers=MANAGER).status_code == 200


def test_another_publisher_sees_nothing(client, demo, seeded):
    assert client.get(f"/v1/statements/{demo['work']['publisher_id']}", headers=OTHER).json()["code"] == "no_catalog"
    for table in ("catalogs", "parties", "works", "recordings", "contracts", "rights_claims", "usage_events", "royalty_entries", "disputes"):
        assert one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["other"])["n"] == 0 < one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["pub"])["n"], table
    with pytest.raises(Exception, match="row-level security"), db.tx(seeded["other"]) as c:
        c.execute("INSERT INTO catalogs (id, tenant_id, name, model_seed) VALUES (%s,%s,'x',1)", [uuid.uuid4(), seeded["pub"]])


def test_idempotent_writes(client, demo):
    again = client.post("/v1/catalog/works", headers={**ANALYST, "Idempotency-Key": "demo-1:work"}, json={"title": "Paper Lanterns", "iswc": "T-917000001-3", "duration_s": 214, "writers": [{"name": "Mara Vance", "ipi": "00523417811", "share": 0.5}, {"name": "Dev Okafor", "ipi": "00523417829", "share": 0.3}, {"party_id": demo["work"]["writers"][2]["party_id"], "share": 0.2}], "publisher_id": demo["work"]["publisher_id"]})
    assert again.status_code == 201 and again.headers["Idempotent-Replay"] == "true" and again.json()["work_id"] == demo["work"]["work_id"]
    assert client.post("/v1/catalog:load", headers=MANAGER, json={"seed": 17}).json()["code"] == "catalog_exists"
