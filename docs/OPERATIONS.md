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

## 4. Metrics

`GET /api/metrics` returns:

- uptime, total requests and server errors
- event counters (`screenings`, `conjunctions`, `anomaly_scans`, `report_exports`)
- per-route count, p50/p95/p99/max latency
- SQLite table counts

The endpoint is intentionally dependency-free. A Prometheus sidecar can scrape
it and convert the JSON to text format, or OpenTelemetry can be added later
without changing the application code.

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
```

## 6. Air-gap restore drill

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

## 7. Release checklist

- [ ] `pytest -q` passes
- [ ] `pytest -m benchmark -s` passes
- [ ] `npm run typecheck` and `npm run build` pass
- [ ] `docker compose config` validates
- [ ] `make bench` results are attached to the release
- [ ] `make loadtest` results are within SLO
- [ ] TLE cache fingerprint and fetch time recorded
- [ ] API key, rate limit and audit path reviewed
- [ ] Restore drill completed in the target enclave