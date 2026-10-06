"""Identity resolution for usage lines, a landmark audio fingerprint, the rights graph with its consistency check, the contract-aware
royalty split with recoupment and dispute holds, and duplicate and spike detection on usage."""
import difflib
import functools
import hashlib

import numpy as np

from . import world

VERSION = "rights-ledger-1"
MATCH_AUTO = 0.85                   # confidence at or above which a line is matched without review
MATCH_REVIEW = 0.6                  # between review and auto the line is held for a person


# ---------------------------------------------------------------- identity resolution

def index(recordings):
    """Lookup tables: by ISRC, and by normalised title tokens for candidate retrieval."""
    by_isrc = {r["isrc"]: r["idx"] for r in recordings}
    by_token = {}
    for r in recordings:
        for tok in set(world.normalise(r["title"]).split()):
            by_token.setdefault(tok, set()).add(r["idx"])
    return {"isrc": by_isrc, "token": by_token}


def artist_key(a):
    a = world.normalise(a)
    if "," in a:                                                                   # "Lind, Quinn" -> "quinn lind"
        parts = [p.strip() for p in a.split(",")]
        a = " ".join(reversed(parts))
    return " ".join(sorted(a.replace("the ", "").split()))


def resolve(line, recordings, idx):
    """-> (recording idx or None, confidence, how)"""
    if line.get("isrc") and line["isrc"] in idx["isrc"]:
        return idx["isrc"][line["isrc"]], 1.0, "isrc"
    nt = world.normalise(line.get("title") or "")
    cands = set()
    for tok in nt.split():
        cands |= idx["token"].get(tok, set())
    if not cands and nt:
        cands = {r["idx"] for r in recordings}                                          # a dropped letter can kill every token: fall back to all
    best, score = None, 0.0
    ak = artist_key(line.get("artist") or "")
    for ci in cands:
        r = recordings[ci]
        ts = difflib.SequenceMatcher(None, nt, world.normalise(r["title"])).ratio()
        as_ = difflib.SequenceMatcher(None, ak, artist_key(r["artist"])).ratio()
        s = 0.6 * ts + 0.4 * as_
        if line.get("isrc") and r["isrc"][:-1] == line["isrc"][:-1]:
            s = max(s, 0.9)                                                             # one wrong check character
        if s > score:
            best, score = ci, s
    return best, round(float(score), 3), "title+artist"


def duplicates(lines):
    """Lines a source reported twice: same source, external asset, date, territory and units."""
    seen, dup = {}, []
    for k, L in enumerate(lines):
        h = hashlib.sha1(f"{L['source']}|{L['external_asset']}|{L['date']}|{L['territory']}|{L['units']}|{L['gross_revenue']}".encode()).hexdigest()
        if h in seen:
            dup.append((k, seen[h]))
        else:
            seen[h] = k
    return dup


def spikes(lines, matched, z=4.0):
    """Per (recording, territory, day) units far above that recording's daily median elsewhere in the file."""
    by = {}
    for k, L in enumerate(lines):
        m = matched[k]
        if m is None:
            continue
        by.setdefault((m, L["territory"], L["date"]), []).append(L["units"])
    per_rec = {}
    for (m, t, d), us in by.items():
        per_rec.setdefault(m, []).append(sum(us))
    out = []
    for (m, t, d), us in by.items():
        ref = np.array(per_rec[m], float)
        if len(ref) < 5:
            continue
        med, mad = np.median(ref), np.median(np.abs(ref - np.median(ref))) + 1e-9
        s = (sum(us) - med) / (1.4826 * mad)
        if s > z:
            out.append({"recording": m, "territory": t, "date": d, "units": int(sum(us)), "median_units_day": int(med), "score": round(float(s), 1), "lines": len(us)})
    return sorted(out, key=lambda x: -x["score"])


# ---------------------------------------------------------------- fingerprint (landmark)

FFT, HOP, FAN, DT_MIN, DT_MAX = 512, 256, 12, 6, 60       # pairs reach past the current note so hashes carry the melody, not the harmonics


def peaks(signal, per_frame=4):
    """Spectrogram peaks: local maxima over a 3-frame by 5-bin neighbourhood, the strongest few per frame. -> [(frame, bin)]"""
    n = (len(signal) - FFT) // HOP
    if n < 3:
        return []
    win = np.hanning(FFT)
    frames = np.lib.stride_tricks.as_strided(signal, shape=(n, FFT), strides=(signal.strides[0] * HOP, signal.strides[0]))
    spec = np.log1p(np.abs(np.fft.rfft(frames * win, axis=1)))
    pad = np.pad(spec, ((1, 1), (2, 2)), mode="constant", constant_values=-1)
    local = np.ones_like(spec, dtype=bool)
    for df in (-1, 0, 1):
        for db in (-2, -1, 0, 1, 2):
            if df or db:
                local &= spec >= pad[1 + df:1 + df + n, 2 + db:2 + db + spec.shape[1]]
    local[:, :3] = False                                                            # ignore the lowest bins, where noise and the envelope live
    local &= spec >= spec.max(axis=1, keepdims=True) - 2.0                         # only peaks within a factor of the frame's strongest: noise never qualifies
    out = []
    for f in range(n):
        bins = np.where(local[f])[0]
        if len(bins) > per_frame:
            bins = bins[np.argsort(spec[f, bins])[-per_frame:]]
        out.extend((f, int(b)) for b in bins)
    return out


def landmarks(signal):
    """Pairs of peaks (anchor, target within FAN frames ahead) -> hash: (bin1, bin2, dt). -> {hash: [anchor frame]}"""
    pk = peaks(signal)
    pk.sort()
    out = {}
    for i, (f1, b1) in enumerate(pk):
        n = 0
        for f2, b2 in pk[i + 1:]:
            if f2 - f1 > DT_MAX:
                break
            if f2 - f1 < DT_MIN:
                continue
            out.setdefault((b1 // 2, b2 // 2, (f2 - f1) // 2), []).append(f1)          # coarse bins and time steps: robust to a shifted frame grid
            n += 1
            if n >= FAN:
                break
    return out


@functools.lru_cache(maxsize=4)
def fingerprint_db(seed):
    """Landmark hashes for every recording's synthetic audio. -> {hash: [(recording, frame)]}, counts"""
    w = world.build(seed)
    db, counts = {}, {}
    for r in w["recordings"]:
        lm = landmarks(world.audio(r))
        counts[r["idx"]] = sum(len(v) for v in lm.values())
        for h, frames in lm.items():
            for f in frames:
                db.setdefault(h, []).append((r["idx"], f))
    return db, counts


def match_clip(db, counts, signal, top=3):
    """Vote on (recording, time offset) across matching hashes; the best is the match, the score the share of the clip's hashes that agreed."""
    lm = landmarks(signal)
    votes = {}
    n_hashes = sum(len(v) for v in lm.values())
    for h, frames in lm.items():
        for f in frames:
            for rec, f0 in db.get(h, []):
                key = (rec, (f0 - f) // 3)                                              # offsets binned: the clip's frame grid is not the recording's
                votes[key] = votes.get(key, 0) + 1
    if not votes:
        return {"matches": [], "clip_hashes": n_hashes}
    ranked = sorted(votes.items(), key=lambda kv: -kv[1])[:top]
    best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 and ranked[1][0][0] != best[0][0] else max([v for (rec, _), v in votes.items() if rec != best[0][0]], default=0)
    return {"matches": [{"recording": rec, "offset_s": round(off * 3 * HOP / world.SR, 1), "votes": v, "score": round(v / max(1, n_hashes), 3)} for (rec, off), v in ranked], "clip_hashes": n_hashes, "best_vs_runner_up": round(best[1] / max(1, second), 1) if second else None}


# ---------------------------------------------------------------- rights graph and royalties

def claims_for(claims, asset_type, asset, right, territory, date):
    """Claims in force for an asset, right, territory and date. A WW claim yields to a territory claim it names in `except`."""
    out = []
    for c in claims:
        if c["asset_type"] != asset_type or c["asset"] != asset or c["right"] != right:
            continue
        if c["territory"] != "WW" and c["territory"] != territory:
            continue
        if c["territory"] == "WW" and territory in c.get("except", []):
            continue
        if c["from"] and date < c["from"] or c["to"] and date > c["to"]:
            continue
        out.append(c)
    return out


def consistency(claims, asset_type, asset, right, territories=world.TERRITORIES, dates=("2026-01-01", "2026-07-01", "2026-12-31")):
    """Overlapping or short claims: for each territory and sample date, do the shares in force sum to 1?"""
    problems = []
    for t in territories:
        for d in dates:
            cs = claims_for(claims, asset_type, asset, right, t, d)
            total = round(sum(c["share"] for c in cs), 4)
            if cs and abs(total - 1.0) > 2e-3:                                        # shares are stated to three decimals
                problems.append({"territory": t, "date": d, "total_share": total, "claims": [{"party": c["party"], "share": c["share"], "territory": c["territory"], "from": c["from"], "to": c["to"]} for c in cs]})
    return problems


def split(w, claims, contracts, usage_line, rec_idx, recoup_state, hold_assets):
    """Royalty entries for one matched usage line. -> list of entries {party, right, amount, status, note}
    recoup_state: {contract idx: recouped so far}, mutated. hold_assets: {(asset_type, asset, right): set of territories, or None for all} under dispute."""
    rec = w["recordings"][rec_idx]
    work = w["works"][rec["work"]]
    pools = world.POOLS["broadcast" if usage_line["source"] == "RiverFM" else "stream"]
    entries = []
    for right, pool_share in pools.items():
        pool = round(usage_line["gross_revenue"] * pool_share, 6)
        if pool <= 0:
            continue
        asset_type, asset = ("recording", rec_idx) if right == "master" else ("work", work["idx"])
        cs = claims_for(claims, asset_type, asset, right, usage_line["territory"], usage_line["date"])
        total = sum(c["share"] for c in cs)
        if not cs:
            entries.append({"party": None, "right": right, "amount": round(pool, 4), "status": "unclaimed", "note": f"no {right} claim for {usage_line['territory']} on {usage_line['date']}"})
            continue
        disputed = (asset_type, asset, right) in hold_assets and (hold_assets[(asset_type, asset, right)] is None or usage_line["territory"] in hold_assets[(asset_type, asset, right)])
        if disputed or abs(total - 1.0) > 2e-3:
            entries.append({"party": None, "right": right, "amount": round(pool, 4), "status": "hold", "note": f"claims sum to {round(total, 3)}" if abs(total - 1.0) > 2e-3 else "asset under dispute"})
            continue
        for c in cs:
            amt = pool * c["share"]
            if right == "master" and c["contract"] is not None:
                k = contracts[c["contract"]]
                if k["recording"] == rec_idx:
                    art_amt = amt * k["artist_share"]
                    label_amt = amt - art_amt
                    entries.append({"party": c["party"], "right": right, "amount": round(label_amt, 4), "status": "payable", "note": f"label share after artist {k['artist_share']:.0%}"})
                    owed = k["advance"] - recoup_state.get(k["idx"], 0.0)
                    if owed > 1e-9:
                        take = min(owed, art_amt)
                        recoup_state[k["idx"]] = recoup_state.get(k["idx"], 0.0) + take
                        entries.append({"party": k["artist"], "right": right, "amount": round(take, 4), "status": "recouped", "note": f"against advance {k['advance']:.0f}"})
                        if art_amt - take > 1e-9:
                            entries.append({"party": k["artist"], "right": right, "amount": round(art_amt - take, 4), "status": "payable", "note": "artist royalty, advance recouped"})
                    else:
                        entries.append({"party": k["artist"], "right": right, "amount": round(art_amt, 4), "status": "payable", "note": "artist royalty"})
                    continue
            entries.append({"party": c["party"], "right": right, "amount": round(amt, 4), "status": "payable", "note": f"{c['share']:.1%} of the {right} pool"})
    return entries
