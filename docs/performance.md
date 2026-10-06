# Performance

Docker stack (one uvicorn process, one worker, Postgres 16) after the demo: 401 works, 588 recordings, 3,196 claims, 3,065 usage
lines, 22,000 royalty entries. Reproduce with `make demo`, then `make load-test`.

## Reads: a work's rights graph and a label's statement, in rotation, closed loop, 10 s per level

| Concurrency | Requests | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|---|
| 1 | 2471 | 247.0 req/s | 3.4 ms | 5.9 ms | 6.4 ms | 0.00% |
| 8 | 3906 | 390.1 req/s | 19.3 ms | 25.8 ms | 39.5 ms | 0.00% |
| 32 | 3031 | 301.2 req/s | 82.6 ms | 91.6 ms | 104.0 ms | 0.00% |

Target from the blueprint: p95 under 500 ms for reads: met. The first run had a p95 of 597 ms at 32 concurrent because the rights
view loaded every claim in the catalog and filtered in Python; it now queries the asset's claims and their parties only. The statement
view is two aggregates over the indexed royalty entries.

## Compute (in-process, one core)

| Work | Time |
|---|---|
| Build the catalog | 0.04 s |
| Fingerprint 586 recordings (30 s of synthetic audio each) | 24 s, once, in the load job |
| Resolve 3,065 usage lines | 2.6 s |
| Match an 8-second clip against the catalog | 0.05 s |
| Royalty run over 3,021 usage lines (22,000 entries) | 1.5 s |
| Consistency check on one asset | under 1 ms |
| Evaluation: three catalogs | about two minutes |

Not measured: a usage file of millions of lines (resolution is linear in lines but each fuzzy line scans its candidate set), real
audio (which would need a real feature extractor), or a catalog of millions of works.
