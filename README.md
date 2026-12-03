# Space Domain Awareness (SDA) & Orbital Conjunction Analyzer

A production-grade, **air-gapped** Space Domain Awareness stack for propagating
real CelesTrak TLE data, screening conjunctions with KD-trees, detecting
maneuvers from historical TLE deltas, and exporting operator-ready CDM reports.

The runtime has **zero external API dependencies**. The only network access is
the explicit `fetch_tle_catalog.py` cache-population step, which is normally run
while building the image or by an operator with a temporary network path.

```
┌─────────────────────────────┐        ┌──────────────────────────────┐
│ Next.js 15 / React 19       │  /api  │ FastAPI / SGP4 / SciPy       │
│ React Three Fiber viewport  │ ─────► │ KD-tree conjunction screener │
│ Recharts / Tailwind console │        │ Anomaly detector + CDM PDF   │
└─────────────────────────────┘        └──────────────┬───────────────┘
                                                     │ read-only
                                       cached CelesTrak TLE catalogue
                                       (active / starlink / debris)
```

## Quick start (Docker Compose)

Requirements: Docker Engine 24+ and Docker Compose v2.

```bash
git clone <this-repo> sda && cd sda
docker compose up --build -d
docker compose logs -f backend frontend
```

Open:

- Dashboard: <http://localhost:3000>
- API docs: <http://localhost:8000/docs>
- Health: <http://localhost:8000/api/health>

Stop:

```bash
docker compose down
```

The Compose stack runs both containers as non-root, with `read_only: true`,
`no-new-privileges`, and no external network calls at runtime.

## Local development

Requirements: Python 3.11+ and Node.js 22+.

```bash
# 1. Backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cd backend
PYTHONPATH=. uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

```bash
# 2. Frontend (second terminal)
cd frontend
npm ci
npm run dev
```

Open <http://localhost:3000>. The Next.js dev server proxies `/api/*` to
`http://localhost:8000` (override with `API_PROXY_TARGET`).

## Real data ingestion / air-gapped refresh

The repository already contains a cached real CelesTrak sample:

- `backend/app/data/tle/active.tle` — active satellites
- `backend/app/data/tle/starlink.tle` — Starlink
- `backend/app/data/tle/debris.tle` — Fengyun-1C, Cosmos-2251 and Iridium-33 debris
- `backend/app/data/tle/catalog_index.json` — checksums and fetch timestamp
- `backend/app/data/tle/history/snapshot_*.json` — sample historical snapshot

Refresh from a connected machine:

```bash
cd backend
python -m app.scripts.fetch_tle_catalog --data-dir app/data/tle
```

Re-index already-present files without touching the network:

```bash
cd backend
python -m app.scripts.fetch_tle_catalog --offline
```

Regenerate the synthetic demonstration history (the real archive is not
redistributed):

```bash
cd backend
python scripts/seed_sample_history.py
```

> The TLE catalogue is real. The historical snapshot used to demonstrate
> maneuver detection is explicitly labelled synthetic in its `producer` field;
> replace it with a genuine archive snapshot for operational use.

## Tests

```bash
# Backend unit + API tests
cd backend
PYTHONPATH=. pytest -q

# Frontend typecheck + production build
cd frontend
npm run typecheck
npm run build
```

The backend tests cover TLE parsing, SGP4 ECI/ECEF/geodetic propagation, KD-tree
screening, anomaly detection, persistence, and the HTTP API (including JSON/PDF
CDM export).

### Benchmarks and load tests

Benchmarks and load generation are implemented in the repository:

```bash
# micro-benchmarks (catalogue, SGP4, screening, anomaly, PDF)
cd backend && PYTHONPATH=. python scripts/run_benchmarks.py --iterations 3

# pytest benchmark smoke tests (deselected by default)
cd backend && PYTHONPATH=. pytest -m benchmark -s

# HTTP load test against a running stack
cd backend && PYTHONPATH=. python scripts/load_test.py   --base-url http://localhost:8000 --concurrency 8 --requests 80
```

See `BENCHMARKS.md` for methodology, baseline results and report formats.
Operational hardening (API key, rate limits, audit log, metrics, persistence,
restore drill) is documented in `docs/OPERATIONS.md`.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Liveness, catalogue count, air-gap mode |
| GET | `/api/catalog/summary` | Source counts, fetch time, fingerprint |
| GET | `/api/catalog` | Search/page catalogue (`search`, `source`, `page`, `page_size`) |
| GET | `/api/catalog/{norad_id}` | One parsed catalogue entry |
| POST | `/api/propagate` | SGP4 ECI/ECEF/geodetic samples for up to 500 objects |
| POST | `/api/conjunctions/screen` | KD-tree conjunction screen, TCA, miss, Pc, risk |
| GET | `/api/conjunctions/latest` | Last in-memory screening result |
| POST | `/api/anomalies/detect` | Compare current TLEs with latest history snapshot |
| GET | `/api/anomalies/latest` | Last anomaly result |
| GET | `/api/summary` | Dashboard aggregate |
| GET | `/api/reports/cdm/{id}?format=json\|pdf` | Export a CDM (JSON/PDF, archived) |
| GET | `/api/history/screenings` | List persisted screening runs |
| GET | `/api/history/screenings/{id}` | Fetch one persisted screening |
| GET | `/api/history/conjunctions` | List persisted conjunctions |
| GET | `/api/metrics` | In-process metrics and database stats |

Example screening request:

```bash
curl -s http://localhost:8000/api/conjunctions/screen \
  -H 'content-type: application/json' \
  -d '{
    "primary_ids": [25544, 20580],
    "secondary_group": "debris",
    "duration_hours": 72,
    "coarse_step_seconds": 30,
    "fine_step_seconds": 1,
    "miss_threshold_km": 5,
    "max_results": 200
  }' | jq '.conjunctions[:3]'
```

## Configuration

All backend settings are environment-driven (see `.env.example`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `SDA_ENV` | `production` | Deployment label |
| `SDA_AIR_GAPPED` | `false` | Reported in `/api/health` |
| `SDA_DATA_DIR` | `backend/app/data/tle` | TLE cache |
| `SDA_HISTORY_DIR` | `.../history` | Historical snapshots |
| `SDA_CACHE_DIR` | `backend/.cache` | Scratch cache (unused at runtime) |
| `SDA_MAX_OBJECTS` | `500` | Max objects per propagation |
| `SDA_MAX_WINDOW_HOURS` | `72` | Max screening window |
| `SDA_CONJUNCTION_THRESHOLD_KM` | `5.0` | Default warning threshold |
| `SDA_CORS_ORIGINS` | `*` | Comma-separated CORS allowlist |
| `SDA_DATABASE_PATH` | `backend/.cache/sda.db` | SQLite history/report store |
| `SDA_AUDIT_LOG` | unset | JSONL audit log path (disabled if empty) |
| `SDA_API_KEY` | unset | Optional API key for `/api/*` |
| `SDA_RATE_LIMIT_PER_MINUTE` | `0` | Per-client request cap (0 disables) |

## Method notes and limitations

- Propagation uses SGP4 from the cached TLEs and a GMST rotation into ECEF.
  Polar motion, precession/nutation and solid-Earth tides are intentionally
  neglected; this is a screening tool, not a precision orbit determination
  system.
- Conjunction screening is a coarse vectorised pass followed by 1 Hz
  re-propagation around each candidate. The candidate gate scales with the
  coarse step so that high-relative-velocity approaches are not missed.
- Pc is a **simplified 2-D Gaussian hard-body approximation**. The position
  sigma and combined hard-body radius are request-configurable
  (`covariance_sigma_km`, `hard_body_radius_km`, default 1 km / 10 m). It is for
  prioritisation only and must not be used for operational conjunction
  assessment.
- The anomaly detector compares TLE mean elements by NORAD ID. Thresholds are
  deliberately explainable and conservative; real archives will produce some
  natural drift, so tune thresholds per constellation.
