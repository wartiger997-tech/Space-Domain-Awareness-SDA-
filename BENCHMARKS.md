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

# custom output files
PYTHONPATH=. python scripts/run_benchmarks.py \
  --iterations 5 \
  --output benchmark-results.json \
  --markdown benchmark-results.md
```

The JSON report includes Python/NumPy/SciPy/SGP4 versions, catalogue size,
per-case min/median/p95/max latency and the exact request parameters.

### Baseline (this machine)

Generated with `--iterations 3` against the cached 18,484-object catalogue:

| benchmark | median ms | p95 ms | max ms |
| --- | ---: | ---: | ---: |
| `catalog_load_forced` | 433.0 | 482.4 | 482.4 |
| `propagate_100_objects_24h_60s` | 5.6 | 7.7 | 7.7 |
| `propagate_500_objects_24h_60s` | 678.8 | 705.3 | 705.3 |
| `anomaly_detect` | 527.3 | 530.1 | 530.1 |
| `conjunction_screen` | 2,445.5 | 2,687.0 | 2,687.0 |
| `render_cdm_pdf` | 6.8 | 8.9 | 8.9 |

The full results are in `backend/benchmark-results.json`.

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
| throughput | 10.4 rps |
| p50 | 231 ms |
| p95 | 2,980 ms |
| p99 | 3,708 ms |
| max | 3,976 ms |
| status | 80 × HTTP 200 |

The screening and anomaly endpoints dominate the tail latency; health and
catalogue endpoints stay in the low hundreds of milliseconds. Full per-case
results are in `backend/loadtest-results.json`.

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