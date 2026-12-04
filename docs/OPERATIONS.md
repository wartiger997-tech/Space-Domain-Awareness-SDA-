# Operations Guide

This guide covers the production controls added on top of the core SDA service:
optional API-key authentication, per-client rate limiting, audit logging,
in-process metrics, SQLite history/report persistence and an air-gap restore
drill.

## 1. Optional API-key authentication

Set `SDA_API_KEY` to enable authentication for every `/api/*` route except
`/api/health`. Clients must send the key in the `X-API-Key` header.

```bash
export SDA_API_KEY="replace-with-a-long-random-value"
cd backend
PYTHONPATH=. uvicorn app.main:app --host 0.0.0.0 --port 8000
```

```bash
curl -H "X-API-Key: replace-with-a-long-random-value" \
  http://localhost:8000/api/catalog/summary
```

When `SDA_API_KEY` is empty (the default), authentication is disabled. The
frontend does not send a key, so leave it empty for the local Compose demo or
put an API gateway in front of the stack that injects the header.

### Roles

`SDA_API_KEYS` maps additional keys to roles (JSON). `SDA_API_KEY` remains an
admin key for backwards compatibility.

```yaml
environment:
  SDA_API_KEYS: '{"analyst-key":"viewer","ops-key":"operator","break-glass":"admin"}'
```

| Role | Read | Screen / export / watchlists | Clear caches |
| --- | --- | --- | --- |
| `viewer` | yes | no | no |
| `operator` | yes | yes | no |
| `admin` | yes | yes | yes |

`GET /api/whoami` reports the caller's role. When auth is disabled every
request is unrestricted and `whoami` returns `{"authenticated": false}`.

## 2. Rate limiting

Set `SDA_RATE_LIMIT_PER_MINUTE` to a positive value to cap requests per client
IP per rolling 60-second window. The default `0` disables the limiter.

```yaml
environment:
  SDA_RATE_LIMIT_PER_MINUTE: "120"
```

Exceeding the cap returns HTTP 429 with `Retry-After: 60`.

## 3. Audit logging

Set `SDA_AUDIT_LOG` to a writable path to emit one JSON object per line for
screening runs, anomaly scans and report exports.

```yaml
environment:
  SDA_AUDIT_LOG: /tmp/sda-audit.jsonl
```

Example record:

```json
{"timestamp":"2026-01-01T00:00:00+00:00","event":"screening","request_id":"abc123","screening_id":1,"count":12,"duration_hours":24}
```

Audit writes never raise; if the path is unwritable the API continues to run.

Tail the log through the API instead of the filesystem (useful in read-only or
Kubernetes deployments):

```bash
curl 'http://localhost:8000/api/audit?limit=50&event=screening'
```

Returns `{"enabled": false}` when no audit path is configured.

## 3b. Signed CDM exports and offline entitlements

Set `SDA_SIGNING_SECRET` to a long random value to enable detached
HMAC-SHA256 signatures:

```bash
curl -D headers.txt -o cdm.json \
  'http://localhost:8000/api/reports/cdm/<id>?format=json&sign=true'
grep -i x-cdm-signature headers.txt
```

Batch exports (`/api/reports/batch`) always include a `manifest.json` with a
per-file SHA-256 and signature when the secret is configured. Verify with any
HMAC-SHA256 tool; the payload is the exact exported bytes.

Offline entitlements are issued with the same secret and capped per request:

```bash
cd backend
PYTHONPATH=. python scripts/issue_license.py \
  --secret "$SDA_SIGNING_SECRET" --customer "Acme" \
  --edition enterprise --max-objects 5000 --days 365
# set the printed token as SDA_LICENSE
curl http://localhost:8000/api/license
```

Requests above `max_objects` receive HTTP 403. No licence server is contacted.

## 3c. Tenants, report archive and release manifests

Map keys to tenants for accounting and an optional per-request object cap:

```yaml
environment:
  SDA_TENANT_KEYS: '{"acme-key":"acme","globex-key":"globex"}'
  SDA_TENANT_MAX_OBJECTS: "5000"
```

`GET /api/tenants` reports configured tenants and request counts;
`sda_tenant_requests_total{tenant="..."}` is exported to Prometheus.

Archived reports (JSON/PDF CDMs and batch ZIPs) are written to
`SDA_ARCHIVE_DIR` with a SHA-256 JSONL manifest and removed after
`SDA_ARCHIVE_RETENTION_DAYS` (default 90):

```bash
curl http://localhost:8000/api/reports/archive
curl -o cdm.json 'http://localhost:8000/api/reports/archive/<name>'
```

For an air-gap release bundle, generate and verify a signed manifest:

```bash
cd backend
python scripts/release_manifest.py create --secret "$SDA_SIGNING_SECRET" \
  --output release-manifest.json sbom.json requirements.txt
python scripts/release_manifest.py verify --secret "$SDA_SIGNING_SECRET" release-manifest.json
```

## 4. Metrics

`GET /api/metrics` returns:

- uptime, total requests and server errors
- event counters (`screenings`, `conjunctions`, `anomaly_scans`, `report_exports`)
- per-route count, p50/p95/p99/max latency
- SQLite table counts
- screening-cache entries, hits, misses, evictions and hit rate

`GET /api/metrics/prometheus` exposes the same data in Prometheus text format
(`sda_requests_total`, `sda_route_latency_p95_ms`, `sda_screen_cache_hits_total`,
`sda_event_total{event="..."}`), so no sidecar conversion is required.

The endpoint is intentionally dependency-free. A Prometheus sidecar can scrape
it and convert the JSON to text format, or OpenTelemetry can be added later
without changing the application code.

### Screening cache

Identical screening requests are cached in-process for `SDA_SCREEN_CACHE_TTL`
seconds (default 300) up to `SDA_SCREEN_CACHE_SIZE` entries (default 32). The
`x-screen-cache: hit|miss` response header and `/api/cache` endpoint expose
hit rates. Set `SDA_SCREEN_CACHE_TTL=0` to disable caching (useful for
benchmarking cold latency).

`GET /api/status` is a single operational snapshot for dashboards and probes:
status, catalogue age/staleness, last screening, cache hit rate, entitlement
days left, archive size and the SSE replay buffer depth.

### Live updates (SSE)

`GET /api/events/stream` emits a `ready` event on connect, then `screening` and
`anomaly_scan` events whenever a request completes, plus a 15-second heartbeat.
It requires no broker and works through an internal ingress.

```bash
curl -N http://localhost:8000/api/events/stream
# reconnect and replay missed events
curl -N -H 'Last-Event-ID: 42' http://localhost:8000/api/events/stream
```

The stream keeps a bounded replay buffer (200 events); reconnecting clients
resume from `Last-Event-ID` without polling.

## 5. Persistence

Set `SDA_DATABASE_PATH` to a writable path to persist:

- screening runs and their conjunctions
- anomaly scans
- exported CDM JSON/PDF bytes

```yaml
environment:
  SDA_DATABASE_PATH: /tmp/sda.db
```

The database is created and migrated automatically. If the path is empty or
unwritable, the service falls back to in-memory state.

History endpoints:

```bash
curl http://localhost:8000/api/history/screenings
curl http://localhost:8000/api/history/screenings/1
curl http://localhost:8000/api/history/conjunctions
curl http://localhost:8000/api/history/anomalies
```

### Watchlists

Operators can persist reusable screening presets (primary/secondary objects,
window, thresholds) and run them with one call:

```bash
curl -X POST http://localhost:8000/api/watchlists \
  -H 'content-type: application/json' \
  -d '{"name":"ISS debris","primary_ids":[25544],"secondary_group":"debris","duration_hours":24}'
curl -X POST http://localhost:8000/api/watchlists/1/screen
curl http://localhost:8000/api/watchlists
```

Watchlists require a writable `SDA_DATABASE_PATH`; the endpoint returns 503
when persistence is disabled. `SDA_MAX_WATCHLISTS` caps the table size.

### Screening comparison and batch evidence packs

```bash
# diff the latest screening against the previous persisted run
curl 'http://localhost:8000/api/history/compare?current_id=12&baseline_id=11'

# ZIP of PDF (or JSON) CDMs for a whole screening
curl -o cdm-batch.zip 'http://localhost:8000/api/reports/batch?screening_id=12&format=pdf'
```

`/api/history/compare` classifies conjunctions as new, resolved, worsened or
improved using a 5-point risk-score delta. `/api/reports/batch` is intended for
insurer/regulator evidence packs; both require persistence to be enabled.

### Catalogue confidence

`GET /api/catalog/quality` reports the age of the cached TLE drop, per-source
counts, how many objects exceed `SDA_CATALOG_MAX_AGE_DAYS` (default 14) and a
`fresh`/`stale` verdict. Use it before a screening to evidence that current
ephemerides were used:

```bash
curl http://localhost:8000/api/catalog/quality
curl 'http://localhost:8000/api/catalog?regime=LEO&page_size=5'
```

## 6. Kubernetes / Helm

A minimal air-gap-friendly chart is provided in `deploy/helm/sda`:

```bash
helm upgrade --install sda deploy/helm/sda \
  --set image.repository=sda/backend --set image.tag=1.0.0 \
  --set config.apiKeys='{"ops-key":"operator"}' \
  --set persistence.size=50Gi
```

It includes a Deployment with non-root/read-only security contexts, readiness
and liveness probes on `/api/health`, a writable PVC for history, an optional
HPA and a PodDisruptionBudget. SLO/alert rules are in
`deploy/monitoring/slo-rules.yml`.

Endurance evidence can be produced with the soak runner, which fails on SLO
breaches (error rate, p95, 5xx):

```bash
cd backend && PYTHONPATH=. python scripts/soak_test.py \
  --base-url http://localhost:8000 --duration 300 --max-p95-ms 1500
```

## 7. Air-gap restore drill

1. On a connected host, refresh the TLE cache:

   ```bash
   cd backend
   python -m app.scripts.fetch_tle_catalog --data-dir app/data/tle
   ```

2. Create a release bundle:

   ```bash
   docker save sda-backend:1.0.0 sda-frontend:1.0.0 -o sda-images.tar
   tar -czf sda-tle-cache.tar.gz backend/app/data/tle
   ```

3. Transfer the bundle into the enclave.
4. Load and start:

   ```bash
   docker load -i sda-images.tar
   tar -xzf sda-tle-cache.tar.gz
   docker compose up -d
   ```

5. Verify:

   ```bash
   curl http://localhost:8000/api/health
   curl http://localhost:3000/api/health
   ```

6. Record the restore time and the catalogue fingerprint from
   `/api/catalog/summary` in the change log.

## 8. Release checklist
- [ ] `pytest -q` passes
- [ ] `pytest -m benchmark -s` passes
- [ ] `npm run typecheck` and `npm run build` pass
- [ ] `docker compose config` validates
- [ ] `make bench` results are attached to the release
- [ ] `make loadtest` results are within SLO
- [ ] TLE cache fingerprint and fetch time recorded
- [ ] API key, rate limit and audit path reviewed
- [ ] Restore drill completed in the target enclave