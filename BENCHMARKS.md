# Benchmark and Load Testing

Benchmarking is part of the repository, not an external service. Everything
runs locally against the cached catalogue and the in-process SGP4/SciPy stack.

## 1. Micro-benchmarks

The benchmark runner measures the real production code paths:

- forced catalogue load (TLE parse + index)
- SGP4 propagation of 100 objects over 24 h at 60 s
- SGP4 propagation of 500 objects over 24 h at 60 s
- anomaly detection over the full catalogue
- KD-tree conjunction screening (5 primaries × 500 debris, 24 h)
- CDM PDF rendering

Run:

```bash
cd backend
PYTHONPATH=. python scripts/run_benchmarks.py --iterations 3
```

Options:

```bash
# fast smoke run
PYTHONPATH=. python scripts/run_benchmarks.py --quick --iterations 2

# cold-cache numbers (clear the screening cache before each iteration)
PYTHONPATH=. python scripts/run_benchmarks.py --iterations 3 --no-cache

# custom output files
PYTHONPATH=. python scripts/run_benchmarks.py \
  --iterations 5 \
  --output benchmark-results.json \
  --markdown benchmark-results.md
```

The JSON report includes Python/NumPy/SciPy/SGP4 versions, catalogue size,
per-case min/median/p95/max latency and the exact request parameters.

### Iteration history (same reference machine)

Each row is a full `--iterations 3` cold-cache run unless noted. The final row
uses `--iterations 5` to reduce scheduler noise. The large iteration-3 gain in
`conjunction_screen` comes from the adaptive coarse-search stride; the
iteration-1 gain in `anomaly_detect` comes from snapshot parse caching.

| iteration | catalog load | propagate 100 | propagate 500 | anomaly | conjunction | CDM PDF |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline (pre-iteration-5) | 446.3 | 6.2 | 652.8 | 476.9 | 2,352.3 | 5.6 |
| iteration 1 (features) | 414.8 | 5.4 | 484.8 | 40.3 | 1,340.2 | 6.8 |
| iteration 2 (batched fine pass) | 373.3 | 5.6 | 480.0 | 43.3 | 1,318.2 | 7.6 |
| iteration 3 (adaptive stride, final) | 455.3 | 5.7 | 506.8 | 49.4 | 542.8 | 8.0 |
| iteration 6 (parse + propagation cache) | 347.2 | 5.5 | 509.0 | 45.3 | 547.4 | 7.8 |
| iteration 7 (RBAC/SSE/signing, final) | 366.6 | 5.7 | 498.0 | 66.8 | 483.4 | 7.2 |
| iteration 8 (replay/tenants/archive) | 337.6 | 5.9 | 485.6 | 41.5 | 498.0 | 7.6 |

All values are milliseconds. Absolute numbers move with host load; the relative
changes are the meaningful signal. Iteration 8 was measured over three
consecutive cold passes (catalog load 350.7 / 341.9 / 348.7 ms, screening
489.6 / 493.6 / 483.5 ms); the table reports the final `--iterations 5` run.

### Baseline (this machine, final run)

Generated with `--iterations 3` against the cached 18,484-object catalogue:

| benchmark | median ms | p95 ms | max ms |
| --- | ---: | ---: | ---: |
| `catalog_load_forced` | 337.6 | 379.2 | 379.2 |
| `propagate_100_objects_24h_60s` | 5.9 | 8.0 | 8.0 |
| `propagate_500_objects_24h_60s` | 485.6 | 579.2 | 579.2 |
| `anomaly_detect` | 41.5 | 402.9 | 402.9 |
| `conjunction_screen` | 498.0 | 661.7 | 661.7 |
| `render_cdm_pdf` | 7.6 | 12.3 | 12.3 |

The full results are in `backend/benchmark-results.json`.

### Warm-cache screening

With the default cache enabled and an identical request repeated, the median
`conjunction_screen` drops to **0.3 ms** (p95 497.5 ms is the first cold call).
This is the expected operator-refresh path: the first screen computes, subsequent
refreshes within `SDA_SCREEN_CACHE_TTL` are served from memory.

## 2. Pytest benchmark smoke tests

Smaller benchmarks are available as pytest tests. They are **deselected by
default** so the normal CI run stays fast:

```bash
cd backend
PYTHONPATH=. pytest -q                 # unit + API tests only
PYTHONPATH=. pytest -m benchmark -s    # benchmark smoke tests
```

Covered cases:

- propagate 10 objects for 2 h
- screen 1 primary × 30 secondaries for 1 h
- render a CDM PDF

## 3. HTTP load test

The load generator exercises the real FastAPI app over HTTP. It uses only
`httpx` and supports concurrency, request count, timeout and randomisation.

Start the stack first:

```bash
docker compose up --build -d
```

Run:

```bash
cd backend
PYTHONPATH=. python scripts/load_test.py \
  --base-url http://localhost:8000 \
  --concurrency 8 \
  --requests 80
```

The default workload mixes health, catalogue, propagation, screening,
anomaly detection and metrics requests. It reports:

- throughput (requests/second)
- status-code counts
- p50/p95/p99/max latency
- per-endpoint latency percentiles
- errors

The JSON report is written to `backend/loadtest-results.json` by default.
Use `--json my-load.json` to change it and `--randomize` to randomise the
endpoint mix.

### Baseline (this machine)

`--concurrency 8 --requests 80` against a local Uvicorn instance:

| metric | value |
| --- | ---: |
| throughput | 61.6 rps |
| p50 | 77.5 ms |
| p95 | 371.4 ms |
| p99 | 485.6 ms |
| max | 597.8 ms |
| status | 80 × HTTP 200 |

The screening and anomaly endpoints dominate the tail latency; health and
catalogue endpoints stay in the low hundreds of milliseconds. A repeat run with
`SDA_SCREEN_CACHE_TTL=0` (cold cache) measured **54.8 rps**, so the gain is
from the faster screen path, not cache hits. Full per-case results are in
`backend/loadtest-results.json`.

Example:

```bash
PYTHONPATH=. python scripts/load_test.py \
  --base-url http://localhost:8000 \
  --concurrency 16 \
  --requests 200 \
  --randomize \
  --json loadtest-results.json
```

## 4. CI integration

The GitHub Actions workflow runs the unit/API suite and the frontend build on
every push. A separate manually-triggered `Benchmark` workflow runs the
micro-benchmarks and load test on demand. Benchmarks are intentionally not run
in CI by default because they are hardware-sensitive; run them before a release
or on a dedicated runner:

```bash
make bench
make loadtest
```

For repeatable release evidence, commit `benchmark-results.json` and
`loadtest-results.json` alongside the release tag, or attach them to the
release notes.