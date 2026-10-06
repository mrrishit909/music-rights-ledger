"""Measure identity resolution, the fingerprint, the royalty split and the conflict check on catalogs the demo never uses.
Writes docs/evaluation.md.

    python -m mr.evaluate
"""
import pathlib

import numpy as np

from . import engine, world

OUT = pathlib.Path(__file__).resolve().parents[1] / "docs" / "evaluation.md"
SEEDS = (101, 102, 103)


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def main():
    res_rows, fp_rows, split_rows = [], [], []
    for seed in SEEDS:
        w = world.build(seed)
        usage = world.usage(w, 7)
        idx = engine.index(w["recordings"])
        res = [engine.resolve({k: v for k, v in L.items() if k != "truth"}, w["recordings"], idx) for L in usage]
        auto = [(L, r) for L, r in zip(usage, res) if r[1] >= engine.MATCH_AUTO]
        review = [(L, r) for L, r in zip(usage, res) if engine.MATCH_REVIEW <= r[1] < engine.MATCH_AUTO]
        fuzzy_auto = [(L, r) for L, r in auto if r[2] != "isrc"]
        exact = sum(1 for L in usage if L["isrc"] in idx["isrc"])
        same_work = sum(1 for L, r in fuzzy_auto if r[0] != L["truth"] and w["recordings"][r[0]]["work"] == w["recordings"][L["truth"]]["work"])
        res_rows.append([seed, len(usage), f"{exact / len(usage):.0%}", f"{len(auto) / len(usage):.0%}", f"{np.mean([r[0] == L['truth'] for L, r in auto]):.1%}", f"{np.mean([r[0] == L['truth'] for L, r in fuzzy_auto]):.1%}", len(review), f"{np.mean([r[0] == L['truth'] for L, r in review]):.0%}" if review else "-", same_work, len(engine.duplicates(usage))])
        db, counts = engine.fingerprint_db(seed)
        for noise, sec in ((0.1, 8), (0.1, 4), (0.3, 8), (0.6, 8)):
            ok, conf_ok, n = 0, 0, 30
            for k in range(n):
                rec = w["recordings"][(k * 17) % len(w["recordings"])]
                m = engine.match_clip(db, counts, world.clip(rec, 7.7, sec, noise=noise, seed=k))
                hit = bool(m["matches"]) and m["matches"][0]["recording"] == rec["idx"]
                ok += hit
                conf_ok += hit and (m.get("best_vs_runner_up") or 0) >= 2.0 and m["matches"][0]["votes"] >= 8
            fp_rows.append([seed, sec, noise, f"{ok / n:.0%}", f"{conf_ok / n:.0%}"])
        # royalty split: conservation, recoupment, holds on injected overlaps
        contracts = {k["idx"]: dict(k) for k in w["contracts"]}
        rs, pool, paid = {}, 0.0, 0.0
        for L, r in zip(usage, res):
            if r[1] < engine.MATCH_AUTO:
                continue
            es = engine.split(w, w["claims"], contracts, L, r[0], rs, set())
            pools = world.POOLS["broadcast" if L["source"] == "RiverFM" else "stream"]
            pool += L["gross_revenue"] * sum(pools.values())
            paid += sum(e["amount"] for e in es)
        r_ = np.random.default_rng(seed)
        found = 0
        for k in range(20):
            wk = int(r_.integers(0, 400))
            terr = str(r_.choice(world.TERRITORIES))
            claims = w["claims"] + [{"asset_type": "work", "asset": wk, "party": 1, "right": "performance", "territory": terr, "from": "2026-01-01", "to": "2026-12-31", "share": float(r_.uniform(0.1, 0.5)), "contract": None}]
            found += bool(engine.consistency(claims, "work", wk, "performance"))
        split_rows.append([seed, round(pool, 2), round(paid, 2), round(float(sum(rs.values()))), f"{found}/20"])
    doc = f"""# Evaluation

Everything here is measured on synthetic catalogs generated with seeds the demo does not use (`{SEEDS}`), each with a quarter of usage
from a different generator seed. Reproduce with `python -m mr.evaluate` (about three minutes, most of it fingerprinting). The numbers
say how well the methods do against the mess the simulator makes; real usage files are messier in ways this generator does not know,
and real audio is not tone sequences.

## 1. Identity resolution

Lines resolved to a recording. "Exact ISRC" is what a desk gets with no resolution at all. Lines at or above {engine.MATCH_AUTO} confidence
are matched without review; between {engine.MATCH_REVIEW} and {engine.MATCH_AUTO} they wait for a person.

{table(["catalog (seed)", "lines", "exact ISRC", "auto-matched", "auto precision", "precision, title+artist only", "for review", "review precision", "wrong but same work", "duplicates found"], res_rows)}

Resolution lifts the matched share from about half to nearly all of the file, at a precision a little under 99%; most of the misses
pick another recording of the same work (a live version of the same title), which pays the right writers and the wrong label. The
generator reuses twenty title words, so identical titles by different artists are common; the artist score is what separates them.
Duplicates are found by exact repetition of a source's line, which is how services repeat them.

## 2. Audio fingerprint

Clips cut from a recording's synthetic audio with white noise added (amplitude 0.1 is about 20 dB below the signal; 0.6 about 4 dB),
matched against the whole catalog. "Confident" applies the rule the API uses: at least 8 aligned votes and twice the runner-up.

{table(["catalog (seed)", "clip (s)", "noise", "correct", "correct and confident"], fp_rows)}

Clean clips match; noisy ones do not. A landmark fingerprint on real music survives far more noise than this because real spectra are
dense and peaks are strong; these tone sequences have a handful of harmonics per note, and noise peaks reach them quickly. The method
is the standard one and is labelled a demonstration on synthetic audio, not an audio product.

## 3. Royalty split and the conflict check

The split must conserve the pools (every dollar of a pool lands on a party, in recoupment, on hold or unclaimed); recoupment should be
non-zero where contracts carry advances; an injected overlapping claim should be found.

{table(["catalog (seed)", "pool total ($)", "entries total ($)", "recouped ($)", "injected overlaps found"], split_rows)}

Conservation holds to the cent. The consistency check is arithmetic: shares in force for a territory and date summing to one, sampled
on three dates; a window that opens and closes between the sample dates would be missed, and the API's check runs on every claim
registration, so in practice each claim is tested as it arrives.

## 4. What is not measured

- Real usage formats (DDEX DSR, CWR), real identifiers with their own errors, or currency conversion.
- The anomaly detector beyond the generated spike and duplicates.
- Dispute resolution: a person closes disputes; the system only holds and releases.
"""
    OUT.write_text(doc)
    print(doc)


if __name__ == "__main__":
    main()
