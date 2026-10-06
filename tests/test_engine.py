"""Unit tests for the catalog, identity resolution, the fingerprint, the rights check and the royalty split: no database."""
import numpy as np

from mr import engine, world

W = world.build()
USAGE = world.usage(W, 1)


def test_catalog_is_deterministic_and_claims_sum_to_one():
    assert world.build()["works"] is W["works"] and len(W["works"]) == 400 and len(W["recordings"]) > 500
    for k in range(0, 400, 40):
        for right in ("performance", "mechanical"):
            assert abs(sum(c["share"] for c in W["claims"] if c["asset_type"] == "work" and c["asset"] == k and c["right"] == right) - 1) < 2e-3
    for rec in W["recordings"][:60]:
        for terr in world.TERRITORIES:
            cs = engine.claims_for(W["claims"], "recording", rec["idx"], "master", terr, "2026-08-01")
            assert abs(sum(c["share"] for c in cs) - 1) < 1e-9, (rec["idx"], terr)          # the worldwide claim yields to the carve-out


def test_normalisation_and_resolution():
    assert world.normalise("Gold Home (Remastered 2024)") == "gold home" and world.normalise("ECHO - Radio Edit") == "echo" and world.normalise("River [Live] (feat. Someone)") == "river"
    assert engine.artist_key("Lind, Quinn") == engine.artist_key("Quinn Lind") and engine.artist_key("The River Papers") == engine.artist_key("River Papers, The")
    idx = engine.index(W["recordings"])
    res = [engine.resolve({k: v for k, v in L.items() if k != "truth"}, W["recordings"], idx) for L in USAGE]
    auto = [(L, r) for L, r in zip(USAGE, res) if r[1] >= engine.MATCH_AUTO]
    acc = np.mean([r[0] == L["truth"] for L, r in auto])
    fuzzy = [(L, r) for L, r in zip(USAGE, res) if r[2] != "isrc" and r[1] >= engine.MATCH_AUTO]
    assert acc > 0.97 and len(auto) > 0.95 * len(USAGE) and np.mean([r[0] == L["truth"] for L, r in fuzzy]) > 0.93
    assert len(engine.duplicates(USAGE)) == 40
    sp = engine.spikes(USAGE, [r[0] for r in res])
    assert sp and sp[0]["territory"] == "DE" and sp[0]["date"] == "2026-08-14"


def test_fingerprint_matches_clean_clips_and_degrades_with_noise():
    db, counts = engine.fingerprint_db(17)
    hits = {0.1: 0, 0.6: 0}
    for noise in hits:
        for k in range(12):
            rec = W["recordings"][k * 31 % len(W["recordings"])]
            m = engine.match_clip(db, counts, world.clip(rec, 9.3, 8, noise=noise, seed=k))
            hits[noise] += bool(m["matches"]) and m["matches"][0]["recording"] == rec["idx"]
    assert hits[0.1] >= 10 and hits[0.6] <= hits[0.1]
    m = engine.match_clip(db, counts, world.clip(W["recordings"][5], 9.3, 8, 0.1, seed=1))
    assert abs(m["matches"][0]["offset_s"] - 9.3) < 0.6


def test_consistency_check_finds_an_overlap():
    assert engine.consistency(W["claims"], "work", 0, "performance") == []
    claims = W["claims"] + [{"asset_type": "work", "asset": 0, "party": 99, "right": "performance", "territory": "DE", "from": "2026-01-01", "to": "2026-12-31", "share": 0.5, "contract": None}]
    p = engine.consistency(claims, "work", 0, "performance")
    assert p and all(x["territory"] == "DE" for x in p) and abs(p[0]["total_share"] - 1.5) < 1e-6
    assert engine.consistency(claims, "work", 0, "performance", dates=("2025-06-01",)) == []           # outside the window


def test_split_conserves_the_pool_recoups_and_holds():
    idx = engine.index(W["recordings"])
    rs, pool_total, entry_total, statuses = {}, 0.0, 0.0, set()
    contracts = {k["idx"]: dict(k) for k in W["contracts"]}
    for L in USAGE[:800]:
        m, conf, _ = engine.resolve({k: v for k, v in L.items() if k != "truth"}, W["recordings"], idx)
        if conf < engine.MATCH_AUTO:
            continue
        es = engine.split(W, W["claims"], contracts, L, m, rs, set())
        pools = world.POOLS["broadcast" if L["source"] == "RiverFM" else "stream"]
        pool_total += L["gross_revenue"] * sum(pools.values())
        entry_total += sum(e["amount"] for e in es)
        statuses |= {e["status"] for e in es}
    assert abs(pool_total - entry_total) < 0.05 and "recouped" in statuses and "payable" in statuses and "hold" not in statuses
    held = engine.split(W, W["claims"], contracts, USAGE[0], USAGE[0]["truth"], {}, {("work", W["recordings"][USAGE[0]["truth"]]["work"], "performance"): None})
    assert any(e["status"] == "hold" and e["right"] == "performance" for e in held) and not any(e["status"] == "hold" and e["right"] == "master" for e in held)
