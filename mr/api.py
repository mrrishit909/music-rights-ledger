"""Public API (modular monolith). Blueprint services map to: catalog (works, recordings, parties), identity resolution (usage
import), fingerprint (match), rights graph (assets/{id}/rights with the consistency check), contract rules and the royalty
calculator (calculate), conflict resolution (disputes and holds), statements, audit. Not built: CWR/DDEX feeds, real audio,
payments. Every dispute is opened and closed by a person.

    uvicorn mr.api:app          python -m core.jobs mr.api      # the worker
"""
import base64
import datetime
import functools
import uuid
from typing import Literal

import numpy as np
from fastapi import Depends, Header, Query
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core import audit, db, jobs
from core.app import Ctx, Problem, create_app, run

from . import engine, world

READ = {"catalog:read", "jobs:read"}
WORK = READ | {"catalog:write", "usage:import", "royalties:run", "disputes:write"}
PERMISSIONS = {"viewer": READ, "analyst": WORK, "rights_manager": WORK | {"catalog:load", "audit:read"}}
app = create_app("music-rights-ledger", PERMISSIONS)
auth = app.state.auth
IdemKey = Header(None, alias="Idempotency-Key")


def worker_ctx(job):
    return Ctx(job["tenant_id"], uuid.UUID(job["payload"]["actor_id"]), "worker", "system")


def catalog(c):
    k = c.execute("SELECT * FROM catalogs").fetchone()
    if not k:
        raise Problem(409, "no_catalog", "load a catalog first: POST /v1/catalog:load")
    return k, world.build(k["model_seed"])


def pid(t, i):
    return uuid.uuid5(t, f"party-{i}")


def wid(t, i):
    return uuid.uuid5(t, f"work-{i}")


def rid(t, i):
    return uuid.uuid5(t, f"recording-{i}")


def kid(t, i):
    return uuid.uuid5(t, f"contract-{i}")


def recordings_db(c):
    """Recordings as the engine wants them, from the database (so registered ones count too)."""
    rows = c.execute("SELECT id, work_id, isrc, title, artist, duration_s FROM recordings ORDER BY sim_index NULLS LAST, id").fetchall()
    return [{"idx": k, "id": r["id"], "work_id": r["work_id"], "isrc": r["isrc"], "title": r["title"], "artist": r["artist"], "duration_s": r["duration_s"]} for k, r in enumerate(rows)]


def claims_db(c, asset_id=None):
    rows = c.execute("SELECT * FROM rights_claims" + (" WHERE asset_id = %s" if asset_id else ""), [asset_id] if asset_id else []).fetchall()
    return [{"id": r["id"], "asset_type": r["asset_type"], "asset": r["asset_id"], "party": r["party_id"], "right": r["right_type"], "territory": r["territory"], "from": str(r["valid_from"]) if r["valid_from"] else None, "to": str(r["valid_to"]) if r["valid_to"] else None, "share": float(r["share"]), "contract": r["contract_id"], "except": list(r["except_territories"] or [])} for r in rows]


def contracts_db(c):
    rows = c.execute("SELECT * FROM contracts").fetchall()
    return {r["id"]: {"idx": r["id"], "label": r["label_id"], "artist": r["artist_id"], "recording": r["recording_id"], "artist_share": float(r["artist_share"]), "advance": float(r["advance"]), "recouped": float(r["recouped"])} for r in rows}


# ---------------------------------------------------------------- catalog

class LoadIn(BaseModel):
    seed: int = Field(17, ge=0, le=10 ** 6)


@app.post("/v1/catalog:load", status_code=202, tags=["catalog"], summary="(+) Load the invented catalog: 400 works, 586 recordings with synthetic audio fingerprints, writers, publishers, labels, artists, claims by territory and window, and label contracts with advances")
def load_catalog(body: LoadIn, ctx: Ctx = Depends(auth("catalog:load")), idem: str | None = IdemKey):
    def work(c):
        if c.execute("SELECT 1 FROM catalogs LIMIT 1").fetchone():
            raise Problem(409, "catalog_exists")
        return 202, jobs.enqueue(c, ctx, "catalog.load", body.model_dump())
    return run(ctx, idem, body, work)


@jobs.handler("catalog.load")
def load_job(c, job):
    t, seed = job["tenant_id"], job["payload"]["seed"]
    w = world.build(seed)
    cid = uuid.uuid5(t, "catalog")
    c.execute("INSERT INTO catalogs (id, tenant_id, name, model_seed) VALUES (%s,%s,'Riverbend repertoire',%s)", [cid, t, seed])
    db.load(c, "parties", ["id", "tenant_id", "name", "party_type", "ipi", "sim_index"], [(pid(t, p["idx"]), t, p["name"], p["type"], p["ipi"], p["idx"]) for p in w["parties"]])
    db.load(c, "works", ["id", "tenant_id", "iswc", "title", "duration_s", "title_key", "sim_index"], [(wid(t, x["idx"]), t, x["iswc"], x["title"], x["duration_s"], world.normalise(x["title"]), x["idx"]) for x in w["works"]])
    _, counts = engine.fingerprint_db(seed)
    db.load(c, "recordings", ["id", "tenant_id", "work_id", "isrc", "title", "artist", "fingerprint", "title_key", "artist_key", "duration_s", "sim_index"], [(rid(t, r["idx"]), t, wid(t, r["work"]), r["isrc"], r["title"], r["artist"], counts[r["idx"]].to_bytes(4, "big"), world.normalise(r["title"]), engine.artist_key(r["artist"]), r["duration_s"], r["idx"]) for r in w["recordings"]])
    db.load(c, "contracts", ["id", "tenant_id", "label_id", "artist_id", "recording_id", "artist_share", "advance", "sim_index"], [(kid(t, k["idx"]), t, pid(t, k["label"]), pid(t, k["artist"]), rid(t, k["recording"]), k["artist_share"], k["advance"], k["idx"]) for k in w["contracts"]])
    rows = []
    for cl in w["claims"]:
        asset = wid(t, cl["asset"]) if cl["asset_type"] == "work" else rid(t, cl["asset"])
        rows.append((uuid.uuid7(), t, cl["asset_type"], asset, pid(t, cl["party"]), cl["right"], cl["territory"], cl["from"], cl["to"], cl["share"], kid(t, cl["contract"]) if cl["contract"] is not None else None, cl.get("except", []), "catalog"))
    db.load(c, "rights_claims", ["id", "tenant_id", "asset_type", "asset_id", "party_id", "right_type", "territory", "valid_from", "valid_to", "share", "contract_id", "except_territories", "source"], rows)
    out = {"catalog_id": cid, "works": len(w["works"]), "recordings": len(w["recordings"]), "parties": {k: sum(1 for p in w["parties"] if p["type"] == k) for k in ("writer", "publisher", "label", "artist")}, "claims": len(rows), "contracts": len(w["contracts"]), "contracts_with_advance": sum(1 for k in w["contracts"] if k["advance"] > 0),
           "licensed_territories": sum(1 for cl in w["claims"] if cl.get("except")), "fingerprints": {"recordings": len(counts), "landmarks_per_recording": int(np.mean(list(counts.values()))), "method": "spectrogram peaks paired across notes into (bin, bin, dt) hashes with time-offset voting, on synthetic tone sequences; not real audio"},
           "pools": world.POOLS, "territories": world.TERRITORIES}
    audit.record(c, worker_ctx(job), "catalog.loaded", "catalog", cid, {"works": len(w["works"]), "recordings": len(w["recordings"])})
    return out


class Writer(BaseModel):
    party_id: uuid.UUID | None = None
    name: str | None = Field(None, max_length=120)
    ipi: str | None = Field(None, max_length=11)
    share: float = Field(gt=0, le=1, description="of the writers' half of performance and quarter of mechanical")


class WorkIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    iswc: str | None = Field(None, pattern=r"^T-\d{9}-\d$")
    duration_s: int = Field(ge=10, le=3600)
    writers: list[Writer] = Field(min_length=1, max_length=8)
    publisher_id: uuid.UUID


@app.post("/v1/catalog/works", status_code=201, tags=["catalog"], summary="Register a composition with its writers and publisher; shares must sum to one, and the standard writer/publisher split becomes claims worldwide")
def post_work(body: WorkIn, ctx: Ctx = Depends(auth("catalog:write")), idem: str | None = IdemKey):
    def work(c):
        catalog(c)
        if abs(sum(wr.share for wr in body.writers) - 1.0) > 1e-6:
            raise Problem(422, "shares_must_sum_to_one", f"writer shares sum to {sum(wr.share for wr in body.writers):.3f}")
        if body.iswc and c.execute("SELECT 1 FROM works WHERE iswc = %s", [body.iswc]).fetchone():
            raise Problem(409, "iswc_exists")
        if not c.execute("SELECT 1 FROM parties WHERE id = %s AND party_type = 'publisher'", [body.publisher_id]).fetchone():
            raise Problem(404, "publisher_not_found")
        w_id = uuid.uuid7()
        c.execute("INSERT INTO works (id, tenant_id, iswc, title, duration_s, title_key) VALUES (%s,%s,%s,%s,%s,%s)", [w_id, ctx.tenant_id, body.iswc, body.title, body.duration_s, world.normalise(body.title)])
        writers = []
        for wr in body.writers:
            p = wr.party_id
            if p is None:
                if not wr.name:
                    raise Problem(422, "writer_needs_name_or_id")
                p = uuid.uuid7()
                c.execute("INSERT INTO parties (id, tenant_id, name, party_type, ipi) VALUES (%s,%s,%s,'writer',%s)", [p, ctx.tenant_id, wr.name, wr.ipi])
            elif not c.execute("SELECT 1 FROM parties WHERE id = %s", [p]).fetchone():
                raise Problem(404, "party_not_found", str(p))
            writers.append((p, wr.share))
        claims = []
        for right, wshare, pshare in (("performance", 0.5, 0.5), ("mechanical", 0.25, 0.75)):
            for p, s in writers:
                claims.append((uuid.uuid7(), ctx.tenant_id, "work", w_id, p, right, "WW", None, None, round(s * wshare, 4), None, [], "registration", ctx.actor_id))
            claims.append((uuid.uuid7(), ctx.tenant_id, "work", w_id, body.publisher_id, right, "WW", None, None, pshare, None, [], "registration", ctx.actor_id))
        db.load(c, "rights_claims", ["id", "tenant_id", "asset_type", "asset_id", "party_id", "right_type", "territory", "valid_from", "valid_to", "share", "contract_id", "except_territories", "source", "created_by"], claims)
        audit.record(c, ctx, "work.registered", "work", w_id, {"title": body.title, "writers": len(writers)})
        return 201, {"work_id": w_id, "title": body.title, "iswc": body.iswc, "writers": [{"party_id": p, "share": s} for p, s in writers], "publisher_id": body.publisher_id, "claims_created": len(claims)}
    return run(ctx, idem, body, work)


class RecordingIn(BaseModel):
    work_id: uuid.UUID
    isrc: str = Field(pattern=r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
    title: str = Field(min_length=1, max_length=200)
    artist: str = Field(min_length=1, max_length=120)
    artist_id: uuid.UUID
    label_id: uuid.UUID
    duration_s: int = Field(ge=10, le=3600)
    artist_share: float = Field(0.2, ge=0, le=0.9)
    advance: float = Field(0, ge=0, le=10 ** 7)
    audio_notes: list[int] | None = Field(None, min_length=8, max_length=64, description="(+) the synthetic recording's note sequence, so it can be fingerprinted")


@app.post("/v1/catalog/recordings", status_code=201, tags=["catalog"], summary="Register a recording of a work with its label contract; the label's master claim worldwide is created and, if audio is given, the fingerprint")
def post_recording(body: RecordingIn, ctx: Ctx = Depends(auth("catalog:write")), idem: str | None = IdemKey):
    def work(c):
        k, w = catalog(c)
        if not c.execute("SELECT 1 FROM works WHERE id = %s", [body.work_id]).fetchone():
            raise Problem(404, "work_not_found")
        if c.execute("SELECT 1 FROM recordings WHERE isrc = %s", [body.isrc]).fetchone():
            raise Problem(409, "isrc_exists")
        for p, kind in ((body.artist_id, "artist"), (body.label_id, "label")):
            if not c.execute("SELECT 1 FROM parties WHERE id = %s AND party_type = %s", [p, kind]).fetchone():
                raise Problem(404, f"{kind}_not_found")
        r_id, k_id = uuid.uuid7(), uuid.uuid7()
        fp = None
        if body.audio_notes:
            rec = {"notes": body.audio_notes, "tempo": 2.2, "timbre": [0.5, 0.3, 0.1]}
            lm = engine.landmarks(world.audio(rec))
            engine.extra_fingerprints(k["model_seed"])[r_id] = lm
            fp = sum(len(v) for v in lm.values()).to_bytes(4, "big")
        c.execute("INSERT INTO recordings (id, tenant_id, work_id, isrc, title, artist, fingerprint, title_key, artist_key, duration_s) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", [r_id, ctx.tenant_id, body.work_id, body.isrc, body.title, body.artist, fp, world.normalise(body.title), engine.artist_key(body.artist), body.duration_s])
        c.execute("INSERT INTO contracts (id, tenant_id, label_id, artist_id, recording_id, artist_share, advance) VALUES (%s,%s,%s,%s,%s,%s,%s)", [k_id, ctx.tenant_id, body.label_id, body.artist_id, r_id, body.artist_share, body.advance])
        c.execute("INSERT INTO rights_claims (id, tenant_id, asset_type, asset_id, party_id, right_type, territory, share, contract_id, source, created_by) VALUES (%s,%s,'recording',%s,%s,'master','WW',1.0,%s,'registration',%s)", [uuid.uuid7(), ctx.tenant_id, r_id, body.label_id, k_id, ctx.actor_id])
        audit.record(c, ctx, "recording.registered", "recording", r_id, {"isrc": body.isrc, "fingerprinted": fp is not None})
        return 201, {"recording_id": r_id, "contract_id": k_id, "isrc": body.isrc, "title": body.title, "artist": body.artist, "fingerprint_landmarks": int.from_bytes(fp, "big") if fp else 0, "master_claim": {"party_id": body.label_id, "territory": "WW", "share": 1.0}}
    return run(ctx, idem, body, work)


@app.get("/v1/assets/{asset_id}/rights", tags=["rights"], summary="The rights graph for a work or recording: every claim by right, territory and window, the consistency check (do shares in force sum to one?), contracts and open disputes")
def rights(asset_id: uuid.UUID, ctx: Ctx = Depends(auth("catalog:read"))):
    with db.tx(ctx.tenant_id) as c:
        catalog(c)
        wk = c.execute("SELECT * FROM works WHERE id = %s", [asset_id]).fetchone()
        rec = c.execute("SELECT * FROM recordings WHERE id = %s", [asset_id]).fetchone()
        if not wk and not rec:
            raise Problem(404, "asset_not_found")
        asset_type = "work" if wk else "recording"
        claims = claims_db(c, asset_id)
        names = {r["id"]: r for r in c.execute("SELECT id, name, party_type FROM parties WHERE id = ANY(%s)", [[cl["party"] for cl in claims]])}
        disputes = c.execute("SELECT id, right_type, reason, status, opened_at FROM disputes WHERE asset_id = %s", [asset_id]).fetchall()
        recs = c.execute("SELECT id, isrc, title, artist FROM recordings WHERE work_id = %s", [asset_id]).fetchall() if wk else []
        contracts = c.execute("SELECT k.*, p.name AS label, a.name AS artist_name FROM contracts k JOIN parties p ON p.id = k.label_id JOIN parties a ON a.id = k.artist_id WHERE k.recording_id = %s", [asset_id]).fetchall() if rec else []
    rights_present = sorted({cl["right"] for cl in claims})
    return jsonable_encoder({"asset_id": asset_id, "asset_type": asset_type, "title": (wk or rec)["title"], "identifier": wk["iswc"] if wk else rec["isrc"], "recordings": recs, "contracts": contracts,
                             "claims": [{**{k_: v for k_, v in cl.items() if k_ != "party"}, "party_id": cl["party"], "party": names[cl["party"]]["name"], "party_type": names[cl["party"]]["party_type"]} for cl in claims],
                             "consistency": {right: engine.consistency(claims, asset_type, asset_id, right) for right in rights_present}, "disputes": disputes})


# ---------------------------------------------------------------- usage and fingerprints

class UsageLine(BaseModel):
    source: str = Field(max_length=40)
    external_asset: str = Field(max_length=60)
    isrc: str | None = None
    title: str | None = None
    artist: str | None = None
    date: datetime.date
    territory: str = Field(max_length=2)
    units: float = Field(ge=0)
    gross_revenue: float = Field(ge=0)


class UsageIn(BaseModel):
    lines: list[UsageLine] = Field(min_length=1, max_length=5000)


@app.post("/v1/usage/import", status_code=201, tags=["usage"], summary="A usage file: each line resolved to a recording by ISRC or by normalised title and artist with a confidence; matched, held for review or unmatched; duplicates and spikes flagged")
def usage_import(body: UsageIn, ctx: Ctx = Depends(auth("usage:import")), idem: str | None = IdemKey):
    def work(c):
        catalog(c)
        recs = recordings_db(c)
        idx = engine.index(recs)
        lines = [L.model_dump() for L in body.lines]
        for L in lines:
            L["date"] = str(L["date"])
        dups = {k: j for k, j in engine.duplicates(lines)}
        imp = uuid.uuid7()
        rows, matched, stats = [], [], {"matched": 0, "review": 0, "unmatched": 0, "duplicates": len(dups), "by_how": {"isrc": 0, "title+artist": 0}}
        ids = [uuid.uuid7() for _ in lines]
        for k, L in enumerate(lines):
            if L["territory"] not in world.TERRITORIES:
                raise Problem(422, "unknown_territory", f"line {k}: {L['territory']}")
            m, conf, how = engine.resolve(L, recs, idx)
            status = "matched" if conf >= engine.MATCH_AUTO else "review" if conf >= engine.MATCH_REVIEW else "unmatched"
            if k in dups:
                status = "duplicate"
            else:
                stats[status] += 1
                if status != "unmatched":
                    stats["by_how"][how] += 1
            matched.append(m if status in ("matched", "review") else None)
            rows.append((ids[k], ctx.tenant_id, L["source"], L["external_asset"], datetime.datetime.fromisoformat(L["date"]).replace(tzinfo=datetime.timezone.utc), L["territory"], L["units"], L["gross_revenue"], recs[m]["id"] if m is not None and status in ("matched", "review") else None, conf, L["isrc"], L["title"], L["artist"], how, status, imp, ids[dups[k]] if k in dups else None, k))
        db.load(c, "usage_events", ["id", "tenant_id", "source", "external_asset", "occurred_at", "territory", "units", "gross_revenue", "matched_recording", "match_confidence", "reported_isrc", "reported_title", "reported_artist", "match_how", "match_status", "import_id", "duplicate_of", "line_no"], rows)
        sp = engine.spikes(lines, matched)
        review = [{"line": k, "reported": {"isrc": L["isrc"], "title": L["title"], "artist": L["artist"]}, "candidate": {"isrc": recs[matched[k]]["isrc"], "title": recs[matched[k]]["title"], "artist": recs[matched[k]]["artist"]} if matched[k] is not None else None, "confidence": rows[k][9]} for k, L in enumerate(lines) if rows[k][14] in ("review", "unmatched")][:20]
        examples = [{"line": k, "reported": {"isrc": L["isrc"], "title": L["title"], "artist": L["artist"]}, "matched": {"isrc": recs[matched[k]]["isrc"], "title": recs[matched[k]]["title"], "artist": recs[matched[k]]["artist"]}, "confidence": rows[k][9], "how": rows[k][13]} for k, L in enumerate(lines) if rows[k][14] == "matched" and rows[k][13] != "isrc"][:8]
        audit.record(c, ctx, "usage.imported", "import", imp, {"lines": len(lines), **{k_: v for k_, v in stats.items() if k_ != "by_how"}})
        return 201, {"import_id": imp, "lines": len(lines), **stats, "gross_revenue": round(sum(L["gross_revenue"] for L in lines), 2), "gross_revenue_duplicates": round(sum(lines[k]["gross_revenue"] for k in dups), 2), "spikes": [{**s, "recording_isrc": recs[s["recording"]]["isrc"], "recording_title": recs[s["recording"]]["title"]} for s in sp[:5]],
                     "fuzzy_matches": examples, "for_review": review, "thresholds": {"auto": engine.MATCH_AUTO, "review": engine.MATCH_REVIEW}, "how": "ISRC first; otherwise normalised title (parentheses, feat., remaster words removed) and artist (surname-first and 'The' handled) scored by sequence similarity, 60/40; one wrong ISRC check character scores 0.9"}
    return run(ctx, idem, body, work)


@functools.lru_cache(maxsize=4)
def extra_fingerprints(seed):
    """Landmarks of recordings registered through the API, by recording id, kept beside the catalog's."""
    return {}


engine.extra_fingerprints = extra_fingerprints


class ClipIn(BaseModel):
    samples_base64: str | None = Field(None, description="float32 little-endian samples at 8 kHz")
    isrc_hint: str | None = None
    synthetic: dict | None = Field(None, description="(+) {recording_isrc, start_s, seconds, noise}: have the generator cut a clip, so the demo needs no audio file")


@app.post("/v1/fingerprints/match", status_code=201, tags=["fingerprints"], summary="Match an audio clip against the repertoire: landmark hashes voted by time offset; the best recording, its offset, the score and the runner-up")
def match(body: ClipIn, ctx: Ctx = Depends(auth("catalog:read")), idem: str | None = IdemKey):
    def work(c):
        k, w = catalog(c)
        if body.synthetic:
            rec = c.execute("SELECT id, sim_index FROM recordings WHERE isrc = %s", [body.synthetic.get("recording_isrc")]).fetchone()
            if not rec or rec["sim_index"] is None:
                raise Problem(404, "recording_not_found", "a synthetic clip needs a catalog recording's ISRC")
            sig = world.clip(w["recordings"][rec["sim_index"]], float(body.synthetic.get("start_s", 9.3)), float(body.synthetic.get("seconds", 8)), float(body.synthetic.get("noise", 0.1)), seed=1)
        elif body.samples_base64:
            raw = base64.b64decode(body.samples_base64)
            if len(raw) < 4 * world.SR * 2:
                raise Problem(422, "clip_too_short", "at least two seconds at 8 kHz")
            sig = np.frombuffer(raw, dtype="<f4").astype(float)
        else:
            raise Problem(422, "no_audio")
        dbase, counts = engine.fingerprint_db(k["model_seed"])
        m = engine.match_clip(dbase, counts, sig)
        by_idx = {r["sim_index"]: r for r in c.execute("SELECT id, isrc, title, artist, sim_index FROM recordings WHERE sim_index IS NOT NULL")}
        out = [{**x, "recording_id": by_idx[x["recording"]]["id"], "isrc": by_idx[x["recording"]]["isrc"], "title": by_idx[x["recording"]]["title"], "artist": by_idx[x["recording"]]["artist"]} for x in m["matches"] if x["recording"] in by_idx]
        extra = extra_fingerprints(k["model_seed"])
        if extra:                                                                       # recordings registered through the API, fingerprinted at registration
            mini = {}
            for r_id, lm in extra.items():
                for h, frames in lm.items():
                    for f in frames:
                        mini.setdefault(h, []).append((r_id, f))
            m2 = engine.match_clip(mini, {}, sig)
            regs = {r["id"]: r for r in c.execute("SELECT id, isrc, title, artist FROM recordings WHERE sim_index IS NULL")}
            out += [{**x, "recording_id": x["recording"], "isrc": regs[x["recording"]]["isrc"], "title": regs[x["recording"]]["title"], "artist": regs[x["recording"]]["artist"]} for x in m2["matches"] if x["recording"] in regs]
            out.sort(key=lambda x: -x["votes"])
            if len(out) > 1 and out[0]["recording_id"] != out[1]["recording_id"]:
                m["best_vs_runner_up"] = round(out[0]["votes"] / max(1, out[1]["votes"]), 1)
        for x in out:
            x.pop("recording", None)
        confident = bool(out) and (m.get("best_vs_runner_up") or 0) >= 2.0 and out[0]["votes"] >= 8
        audit.record(c, ctx, "fingerprint.matched", "catalog", k["id"], {"votes": out[0]["votes"] if out else 0, "confident": confident})
        return 201, {"clip_seconds": round(len(sig) / world.SR, 1), "clip_landmarks": m["clip_hashes"], "matches": out, "best_vs_runner_up": m.get("best_vs_runner_up"), "confident": confident, "rule": "confident when the best has at least 8 aligned votes and twice the runner-up",
                     "method": "spectrogram peaks paired across notes into (bin, bin, dt) hashes, votes on (recording, time offset); on synthetic tone sequences, which is not real audio"}
    return run(ctx, idem, body, work)


# ---------------------------------------------------------------- royalties, claims, disputes, statements

class CalcIn(BaseModel):
    period_from: datetime.date = datetime.date.fromisoformat(world.PERIOD[0])
    period_to: datetime.date = datetime.date.fromisoformat(world.PERIOD[1])


@app.post("/v1/royalties/calculate", status_code=201, tags=["royalties"], summary="Split every matched usage in the period by right-type pool and the claims in force for its territory and date, apply label contracts (artist share, advance recoupment), hold anything under dispute or with inconsistent claims; replaces the period's previous run")
def calculate(body: CalcIn, ctx: Ctx = Depends(auth("royalties:run")), idem: str | None = IdemKey):
    def work(c):
        catalog(c)
        claims = claims_db(c)
        contracts = contracts_db(c)
        for v in contracts.values():
            v["recouped"] = 0.0                                                         # the run recomputes recoupment from the period's own usage
        recs = {r["id"]: r for r in c.execute("SELECT id, work_id, isrc, title FROM recordings")}
        holds = {}
        for d in c.execute("SELECT asset_type, asset_id, right_type, evidence FROM disputes WHERE status = 'open'"):
            terrs = {p_["territory"] for p_ in (d["evidence"] or {}).get("problems", [])} or None       # a dispute from the consistency check holds its territories; one opened by hand holds everywhere
            holds[(d["asset_type"], d["asset_id"], d["right_type"])] = terrs
        usage = c.execute("SELECT * FROM usage_events WHERE match_status = 'matched' AND occurred_at::date BETWEEN %s AND %s ORDER BY occurred_at, line_no", [body.period_from, body.period_to]).fetchall()
        run_id = uuid.uuid7()
        c.execute("DELETE FROM royalty_entries WHERE usage_id IN (SELECT id FROM usage_events WHERE occurred_at::date BETWEEN %s AND %s)", [body.period_from, body.period_to])
        rows, totals, by_status, by_terr, unclaimed = [], {}, {}, {}, []
        w_recs = {}
        for u in usage:
            rec = recs[u["matched_recording"]]
            line = {"source": u["source"], "territory": u["territory"], "date": str(u["occurred_at"].date()), "gross_revenue": float(u["gross_revenue"])}
            w_recs.setdefault(rec["id"], {"idx": rec["id"], "work": rec["work_id"]})
            fake_w = {"recordings": w_recs, "works": {rec["work_id"]: {"idx": rec["work_id"]}}}
            entries = engine.split(fake_w, claims, contracts, line, rec["id"], recoup_state, holds)
            for e in entries:
                rows.append((uuid.uuid7(), ctx.tenant_id, u["id"], e["party"], e["amount"], "USD", engine.VERSION, e["status"], e["right"], e["note"], run_id))
                by_status[e["status"]] = by_status.get(e["status"], 0.0) + e["amount"]
                by_terr.setdefault(u["territory"], {}).setdefault(e["status"], 0.0)
                by_terr[u["territory"]][e["status"]] += e["amount"]
                if e["party"]:
                    totals[e["party"]] = totals.get(e["party"], 0.0) + (e["amount"] if e["status"] == "payable" else 0.0)
                if e["status"] == "unclaimed":
                    unclaimed.append({"usage_id": u["id"], "isrc": rec["isrc"], "right": e["right"], "territory": u["territory"], "amount": round(e["amount"], 2), "why": e["note"]})
        db.load(c, "royalty_entries", ["id", "tenant_id", "usage_id", "party_id", "amount", "currency", "rule_version", "status", "right_type", "note", "run_id"], rows)
        for k_, v in recoup_state.items():
            c.execute("UPDATE contracts SET recouped = %s WHERE id = %s", [round(v, 2), k_])
        names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM parties")}
        top = sorted(totals.items(), key=lambda kv: -kv[1])[:10]
        audit.record(c, ctx, "royalties.calculated", "run", run_id, {"usage_lines": len(usage), "entries": len(rows), **{k_: round(v, 2) for k_, v in by_status.items()}})
        return 201, {"run_id": run_id, "period": [str(body.period_from), str(body.period_to)], "usage_lines": len(usage), "entries": len(rows), "gross_revenue": round(sum(float(u["gross_revenue"]) for u in usage), 2), "by_status": {k_: round(v, 2) for k_, v in by_status.items()}, "by_territory": {t_: {k_: round(v, 2) for k_, v in d.items()} for t_, d in by_terr.items()},
                     "recouped_by_contract": {str(k_): round(v, 2) for k_, v in recoup_state.items() if v > 0}, "top_payable": [{"party_id": p, "party": names.get(p), "amount": round(v, 2)} for p, v in top], "unclaimed_examples": unclaimed[:6], "rule_version": engine.VERSION,
                     "how": "pools by source (streaming 52% master, 6.5% mechanical, 6.5% performance; broadcast 22% performance), claims in force by territory and date with worldwide claims yielding to carve-outs, label contracts take the artist's share and recoup the advance first; claims that do not sum to one or assets under dispute go to hold"}
    recoup_state = {}
    return run(ctx, idem, body, work)


class ClaimIn(BaseModel):
    asset_id: uuid.UUID
    party_id: uuid.UUID
    right_type: Literal["performance", "mechanical", "master"]
    territory: str = Field(max_length=2)
    valid_from: datetime.date | None = None
    valid_to: datetime.date | None = None
    share: float = Field(gt=0, le=1)
    open_dispute_on_conflict: bool = True


@app.post("/v1/rights/claims", status_code=201, tags=["rights"], summary="(+) Register a claim; the consistency check runs on the asset and right, and an overlap opens a dispute with the evidence, which moves that asset's money to hold at the next calculation")
def post_claim(body: ClaimIn, ctx: Ctx = Depends(auth("catalog:write")), idem: str | None = IdemKey):
    def work(c):
        catalog(c)
        asset_type = "work" if c.execute("SELECT 1 FROM works WHERE id = %s", [body.asset_id]).fetchone() else "recording" if c.execute("SELECT 1 FROM recordings WHERE id = %s", [body.asset_id]).fetchone() else None
        if not asset_type:
            raise Problem(404, "asset_not_found")
        if body.territory != "WW" and body.territory not in world.TERRITORIES:
            raise Problem(422, "unknown_territory")
        if not c.execute("SELECT 1 FROM parties WHERE id = %s", [body.party_id]).fetchone():
            raise Problem(404, "party_not_found")
        if (asset_type == "work") == (body.right_type == "master"):
            raise Problem(422, "right_does_not_fit_asset", "works carry performance and mechanical rights; recordings carry master rights")
        cl_id = uuid.uuid7()
        c.execute("INSERT INTO rights_claims (id, tenant_id, asset_type, asset_id, party_id, right_type, territory, valid_from, valid_to, share, source, created_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'registration',%s)", [cl_id, ctx.tenant_id, asset_type, body.asset_id, body.party_id, body.right_type, body.territory, body.valid_from, body.valid_to, body.share, ctx.actor_id])
        claims = claims_db(c, body.asset_id)
        problems = engine.consistency(claims, asset_type, body.asset_id, body.right_type)
        dispute = None
        if problems and body.open_dispute_on_conflict:
            dispute = uuid.uuid7()
            names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM parties")}
            evidence = {"claim_id": str(cl_id), "problems": problems[:6], "parties": {str(p): names.get(p) for pr in problems for cl in pr["claims"] for p in [cl["party"]]}}
            c.execute("INSERT INTO disputes (id, tenant_id, asset_id, asset_type, right_type, reason, evidence, opened_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [dispute, ctx.tenant_id, body.asset_id, asset_type, body.right_type, f"claims for {body.right_type} sum to more than one in {sorted({p['territory'] for p in problems})}", Jsonb(jsonable_encoder(evidence)), ctx.actor_id])
            audit.record(c, ctx, "dispute.opened", "dispute", dispute, {"asset_id": str(body.asset_id), "right": body.right_type, "territories": sorted({p["territory"] for p in problems})})
        audit.record(c, ctx, "claim.registered", "claim", cl_id, {"asset_id": str(body.asset_id), "right": body.right_type, "territory": body.territory, "share": body.share, "conflict": bool(problems)})
        return 201, {"claim_id": cl_id, "asset_type": asset_type, "consistency_problems": problems, "dispute_id": dispute, "note": "the claim is recorded as stated; the overlap is not resolved by the system, it is held for a person"}
    return run(ctx, idem, body, work)


class DisputeIn(BaseModel):
    asset_id: uuid.UUID
    right_type: Literal["performance", "mechanical", "master"]
    reason: str = Field(min_length=5, max_length=300)
    evidence: dict = Field(default_factory=dict)


@app.post("/v1/disputes", status_code=201, tags=["disputes"], summary="Open a dispute on an asset and right by hand; the next calculation holds that asset's money")
def post_dispute(body: DisputeIn, ctx: Ctx = Depends(auth("disputes:write")), idem: str | None = IdemKey):
    def work(c):
        catalog(c)
        asset_type = "work" if c.execute("SELECT 1 FROM works WHERE id = %s", [body.asset_id]).fetchone() else "recording" if c.execute("SELECT 1 FROM recordings WHERE id = %s", [body.asset_id]).fetchone() else None
        if not asset_type:
            raise Problem(404, "asset_not_found")
        d_id = uuid.uuid7()
        c.execute("INSERT INTO disputes (id, tenant_id, asset_id, asset_type, right_type, reason, evidence, opened_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [d_id, ctx.tenant_id, body.asset_id, asset_type, body.right_type, body.reason, Jsonb(body.evidence), ctx.actor_id])
        audit.record(c, ctx, "dispute.opened", "dispute", d_id, {"asset_id": str(body.asset_id), "right": body.right_type, "by_hand": True})
        return 201, {"dispute_id": d_id, "status": "open"}
    return run(ctx, idem, body, work)


@app.post("/v1/disputes/{dispute_id}/resolve", tags=["disputes"], summary="(+) Close a dispute with a resolution note; the held money is released at the next calculation")
def resolve_dispute(dispute_id: uuid.UUID, resolution: str = Query(min_length=5, max_length=300), ctx: Ctx = Depends(auth("disputes:write")), idem: str | None = IdemKey):
    def work(c):
        d = c.execute("SELECT * FROM disputes WHERE id = %s FOR UPDATE", [dispute_id]).fetchone()
        if not d:
            raise Problem(404, "dispute_not_found")
        if d["status"] != "open":
            raise Problem(409, "already_resolved")
        c.execute("UPDATE disputes SET status = 'resolved', resolved_at = now(), evidence = evidence || %s WHERE id = %s", [Jsonb({"resolution": resolution, "resolved_by": str(ctx.actor_id)}), dispute_id])
        audit.record(c, ctx, "dispute.resolved", "dispute", dispute_id, {"resolution": resolution[:80]})
        return 200, {"dispute_id": dispute_id, "status": "resolved"}
    return run(ctx, idem, {"resolution": resolution}, work)


@app.get("/v1/statements/{party_id}", tags=["statements"], summary="A party's statement for the latest run: payable, recouped and held by right and territory, with the top usages behind it")
def statement(party_id: uuid.UUID, ctx: Ctx = Depends(auth("catalog:read"))):
    with db.tx(ctx.tenant_id) as c:
        catalog(c)
        p = c.execute("SELECT * FROM parties WHERE id = %s", [party_id]).fetchone()
        if not p:
            raise Problem(404, "party_not_found")
        rows = c.execute("SELECT e.status, e.right_type, u.territory, u.source, sum(e.amount) AS amount, count(*) AS n FROM royalty_entries e JOIN usage_events u ON u.id = e.usage_id WHERE e.party_id = %s GROUP BY 1,2,3,4 ORDER BY amount DESC", [party_id]).fetchall()
        top = c.execute("SELECT r.isrc, r.title, sum(e.amount) AS amount, sum(u.units) AS units FROM royalty_entries e JOIN usage_events u ON u.id = e.usage_id JOIN recordings r ON r.id = u.matched_recording WHERE e.party_id = %s AND e.status = 'payable' GROUP BY 1,2 ORDER BY amount DESC LIMIT 8", [party_id]).fetchall()
        holds = c.execute("SELECT d.id, d.reason, d.right_type, w.title FROM disputes d LEFT JOIN works w ON w.id = d.asset_id WHERE d.status = 'open' AND d.asset_id IN (SELECT asset_id FROM rights_claims WHERE party_id = %s)", [party_id]).fetchall()
        contracts = c.execute("SELECT k.advance, k.recouped, r.isrc FROM contracts k JOIN recordings r ON r.id = k.recording_id WHERE k.artist_id = %s", [party_id]).fetchall()
    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0.0) + float(r["amount"])
    return jsonable_encoder({"party": {"id": party_id, "name": p["name"], "type": p["party_type"], "ipi": p["ipi"]}, "totals": {k_: round(v, 2) for k_, v in by_status.items()}, "lines": rows, "top_recordings": top, "disputes_touching_this_party": holds, "contracts": contracts, "currency": "USD"})
