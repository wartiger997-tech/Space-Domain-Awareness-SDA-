# Chaos and Resilience Runbook

These experiments validate the SDA appliance under failure. Run them in a
staging cluster or against a disposable Compose stack, never production.

## 1. Pod kill (Kubernetes)

```bash
kubectl delete pod -l app.kubernetes.io/name=sda --wait=false
kubectl get pods -l app.kubernetes.io/name=sda -w
curl -fsS http://<service>/api/health
```

Expected: readiness probe removes the pod, the Deployment recreates it, and
`/api/health` returns 200 with the catalogue count once ready. No 5xx should be
visible through the Service for more than a few seconds.

## 2. Latency injection

With a service mesh or `toxiproxy`:

```bash
toxiproxy-cli create sda-backend --listen 0.0.0.0:8220 --upstream 127.0.0.1:8000
toxiproxy-cli toxic add sda-backend --type latency --attribute latency=800 --attribute jitter=200
```

Expected: p95 latency alert fires after 10 minutes (`SDAHighLatency`), the
screening cache continues to serve hits, and the SSE heartbeat keeps clients
connected.

## 3. Archive/volume outage

Unmount or make the archive volume read-only, then export a CDM.

Expected: the API still returns the CDM; archive `store` failures must not
break the export path. `/api/status` reports the archive as unavailable.

## 4. Licence expiry

Set `SDA_LICENSE` to a token that expired yesterday and restart.

Expected: the service starts, `/api/license` reports `{"licensed": false}`, and
requests are not blocked (unlicensed operation is allowed). A deployment that
requires enforcement should fail readiness instead.

## 5. Air-gap restore drill

Follow `docs/OPERATIONS.md` section 7, then run:

```bash
cd backend && PYTHONPATH=. python scripts/soak_test.py \
  --base-url http://localhost:8000 --duration 120 --max-p95-ms 1500
```

Expected: `passed=true`, zero 5xx, p95 under SLO.

## 6. Tenant noisy neighbour

Configure two tenants with different `SDA_TENANT_MAX_OBJECTS` and run
concurrent screenings.

Expected: the capped tenant receives 403 above its limit, the other tenant is
unaffected, and `sda_tenant_requests_total` separates the traffic.