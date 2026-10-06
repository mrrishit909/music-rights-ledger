"""An invented music catalog: works with writers and publishers, recordings with labels and artists, rights claims by territory and
window, a label contract with an advance to recoup, usage reports from streaming services and broadcasters with the usual mess in
titles and identifiers, and "audio" that is a synthetic tone sequence per recording so a landmark fingerprint has something to match.
Everything is a pure function of a seed. Nothing here is a real song, person or company."""
import functools
import re

import numpy as np

TERRITORIES = ["US", "GB", "DE", "FR", "JP"]
RIGHTS = ["performance", "mechanical", "master"]
POOLS = {"stream": {"master": 0.52, "mechanical": 0.065, "performance": 0.065}, "broadcast": {"master": 0.0, "mechanical": 0.0, "performance": 0.22}}      # share of gross revenue per right type, by usage source
WORDS = ["river", "night", "gold", "silver", "echo", "home", "fire", "slow", "light", "run", "blue", "stone", "paper", "wire", "summer", "ghost", "glass", "north", "letter", "wild"]
FIRST = ["Ana", "Ben", "Chloe", "Dev", "Elena", "Femi", "Grace", "Hugo", "Ines", "Jonah", "Kira", "Leo", "Mara", "Nils", "Odile", "Priya", "Quinn", "Rosa", "Sam", "Tomas"]
LAST = ["Alder", "Brook", "Castell", "Drummond", "Esposito", "Farah", "Gold", "Hale", "Ivers", "Jang", "Kowalski", "Lind", "Moreau", "Nakamura", "Okafor", "Petrov", "Reyes", "Sato", "Tan", "Vance"]
SR = 8000                                   # synthetic audio sample rate
SECONDS = 30                                # length of each synthetic recording
PERIOD = ("2026-07-01", "2026-09-30")       # the royalty period the demo calculates


def normalise(s):
    s = s.lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)                                          # (remastered 2024), [live]
    s = re.sub(r"\b(feat|ft|featuring)\b.*", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(the|a|an|remaster(ed)?|version|edit|mix|radio|live|mono|stereo)\b", " ", s)
    return " ".join(s.split())


@functools.lru_cache(maxsize=8)
def build(seed=17):
    r = np.random.default_rng(seed)
    parties = []

    def party(kind, name=None, ipi=True):
        p = {"idx": len(parties), "name": name or f"{FIRST[r.integers(0, 20)]} {LAST[r.integers(0, 20)]}", "type": kind, "ipi": f"{int(r.integers(10 ** 8, 10 ** 9))}" if ipi else None}
        parties.append(p)
        return p["idx"]
    writers = [party("writer") for _ in range(60)]
    publishers = [party("publisher", name=f"{LAST[r.integers(0, 20)]} Music Publishing", ipi=True) for _ in range(6)]
    labels = [party("label", name=f"{WORDS[r.integers(0, 20)].title()} Records", ipi=False) for _ in range(5)]
    artists = [party("artist", name=f"{FIRST[r.integers(0, 20)]} {LAST[r.integers(0, 20)]}" if r.random() < 0.6 else f"The {WORDS[r.integers(0, 20)].title()} {WORDS[r.integers(0, 20)].title()}s", ipi=False) for _ in range(40)]
    works, recordings, claims, contracts = [], [], [], []
    for k in range(400):
        title = " ".join(w.title() for w in r.choice(WORDS, int(r.integers(1, 4)), replace=False))
        ws = list(r.choice(writers, int(r.integers(1, 4)), replace=False))
        shares = r.dirichlet(np.ones(len(ws)) * 3)
        pub = int(r.choice(publishers))
        w = {"idx": k, "iswc": f"T-{seed:03d}{k:06d}-{int(r.integers(0, 10))}", "title": title, "duration_s": int(r.integers(150, 320)), "writers": [(int(a), round(float(s), 3)) for a, s in zip(ws, shares)], "publisher": pub}
        works.append(w)
        for right in ("performance", "mechanical"):
            for a, s in w["writers"]:
                claims.append({"asset_type": "work", "asset": k, "party": a, "right": right, "territory": "WW", "from": None, "to": None, "share": round(s * (0.5 if right == "performance" else 0.25), 4), "contract": None})
            claims.append({"asset_type": "work", "asset": k, "party": pub, "right": right, "territory": "WW", "from": None, "to": None, "share": 0.5 if right == "performance" else 0.75, "contract": None})
        for j in range(int(r.integers(1, 3))):
            art = int(r.choice(artists))
            lab = int(r.choice(labels))
            rec = {"idx": len(recordings), "work": k, "isrc": f"QZ{seed % 100:02d}{len(recordings):07d}", "title": title + (" (Live)" if j == 1 and r.random() < 0.3 else ""), "artist": parties[art]["name"], "artist_party": art, "label": lab, "duration_s": w["duration_s"] + int(r.integers(-20, 20)), "notes": [int(x) for x in r.integers(45, 81, 48)], "tempo": float(r.uniform(1.5, 3.5)), "timbre": [float(x) for x in r.uniform(0.1, 0.9, 3)]}
            recordings.append(rec)
            cid = len(contracts)
            contracts.append({"idx": cid, "label": lab, "artist": art, "recording": rec["idx"], "artist_share": round(float(r.uniform(0.15, 0.25)), 2), "advance": round(float(r.choice([0, 0, 2000, 5000, 12000]))), "recouped": 0.0})
            # master rights: the label worldwide, except where a licensee holds a territory for a window
            if r.random() < 0.3:
                lic_terr = str(r.choice(["DE", "JP", "FR"]))
                claims.append({"asset_type": "recording", "asset": rec["idx"], "party": lab, "right": "master", "territory": "WW", "from": None, "to": None, "share": 1.0, "contract": cid, "except": [lic_terr]})
                claims.append({"asset_type": "recording", "asset": rec["idx"], "party": int(r.choice(labels)), "right": "master", "territory": lic_terr, "from": "2025-01-01", "to": "2027-12-31", "share": 1.0, "contract": cid})
            else:
                claims.append({"asset_type": "recording", "asset": rec["idx"], "party": lab, "right": "master", "territory": "WW", "from": None, "to": None, "share": 1.0, "contract": cid})
    return {"seed": seed, "parties": parties, "works": works, "recordings": recordings, "claims": claims, "contracts": contracts, "writers": writers, "publishers": publishers, "labels": labels, "artists": artists}


def mangle(r, rec, parties):
    """How a usage report refers to a recording: sometimes the ISRC, sometimes a title and artist with the usual damage."""
    title, artist = rec["title"], rec["artist"]
    kind = r.random()
    if kind < 0.55:
        return {"isrc": rec["isrc"], "title": title, "artist": artist}
    t = title
    if r.random() < 0.3:
        t = t + str(r.choice([" (Remastered 2024)", " - Radio Edit", " [Live]", " (feat. " + parties[int(r.integers(0, 40))]["name"] + ")"]))
    if r.random() < 0.3:
        t = t.upper() if r.random() < 0.5 else t.lower()
    if r.random() < 0.25 and len(t) > 6:
        i = int(r.integers(1, len(t) - 1))
        t = t[:i] + t[i + 1:]                                                         # a dropped letter
    a = artist
    if r.random() < 0.3:
        a = a.replace("The ", "") if a.startswith("The ") else a + ", The"
    if r.random() < 0.2:
        a = a.split(" ")[-1] + ", " + " ".join(a.split(" ")[:-1])
    return {"isrc": None if r.random() < 0.8 else rec["isrc"][:-1] + "X", "title": t, "artist": a}


def usage(w, seed, n=3000):
    """Usage lines for the period from two streaming services and one broadcaster, with inconsistent references, duplicates and a spike."""
    r = np.random.default_rng([w["seed"], seed])
    lines = []
    pop = r.dirichlet(np.ones(len(w["recordings"])) * 0.3)                            # a few recordings take most of the plays
    days = np.arange(np.datetime64(PERIOD[0]), np.datetime64(PERIOD[1]) + 1)
    for k in range(n):
        rec = w["recordings"][int(r.choice(len(w["recordings"]), p=pop))]
        src = str(r.choice(["Streamly", "Tunewave", "RiverFM"], p=[0.5, 0.35, 0.15]))
        terr = str(r.choice(TERRITORIES, p=[0.4, 0.2, 0.15, 0.15, 0.1]))
        ref = mangle(r, rec, w["parties"])
        day = str(days[int(r.integers(0, len(days)))])
        if src == "RiverFM":
            units, rev = int(r.integers(1, 6)), round(float(r.uniform(4, 40)), 2)
        else:
            units = int(r.lognormal(7, 1.2))
            rev = round(units * float(r.uniform(0.0028, 0.0042)), 2)
        lines.append({"source": src, "external_asset": f"{src[:2].upper()}-{int(r.integers(10 ** 6, 10 ** 7))}", "isrc": ref["isrc"], "title": ref["title"], "artist": ref["artist"], "date": day, "territory": terr, "units": units, "gross_revenue": rev, "truth": rec["idx"]})
    # duplicates: the same lines reported twice by one service
    for k in range(40):
        lines.append(dict(lines[int(r.integers(0, n))]))
    # a spike: one recording's plays in one territory on one day multiplied
    hot = w["recordings"][int(np.argmax(pop))]
    for k in range(25):
        lines.append({"source": "Tunewave", "external_asset": f"TU-{int(r.integers(10 ** 6, 10 ** 7))}", "isrc": hot["isrc"], "title": hot["title"], "artist": hot["artist"], "date": "2026-08-14", "territory": "DE", "units": int(r.integers(80000, 120000)), "gross_revenue": round(float(r.uniform(250, 400)), 2), "truth": hot["idx"]})
    r.shuffle(lines)
    return lines


def audio(rec, seconds=SECONDS, sr=SR):
    """A synthetic recording: a repeating note sequence with harmonics, at the recording's tempo. Not music, but it has peaks."""
    t = np.arange(int(seconds * sr)) / sr
    out = np.zeros_like(t)
    step = 1.0 / rec["tempo"]
    for k, n in enumerate(rec["notes"] * int(np.ceil(seconds / (step * len(rec["notes"]))) + 1)):
        start = k * step
        if start >= seconds:
            break
        seg = (t >= start) & (t < start + step)
        f = 440.0 * 2 ** ((n - 69) / 12)
        env = 0.6 + 0.4 * np.exp(-(t[seg] - start) * 2.5)                             # a sustained note with a soft attack decay
        h = rec.get("timbre", [0.5, 0.25, 0.1])
        out[seg] += env * (np.sin(2 * np.pi * f * t[seg]) + h[0] * np.sin(2 * np.pi * 2 * f * t[seg]) + h[1] * np.sin(2 * np.pi * 3 * f * t[seg]) + h[2] * np.sin(2 * np.pi * 5 * f * t[seg]))
    return out / (np.abs(out).max() + 1e-9)


def clip(rec, start_s, seconds, noise=0.1, seed=0):
    r = np.random.default_rng(seed)
    a = audio(rec)
    s = a[int(start_s * SR):int((start_s + seconds) * SR)]
    return s + r.normal(0, noise, len(s))
