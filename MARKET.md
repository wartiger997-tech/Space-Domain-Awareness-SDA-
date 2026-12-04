# Market Viability & Commercialisation Plan

## 1. Executive summary

The Space Domain Awareness (SDA) & Orbital Conjunction Analyzer is a
production-grade, air-gapped conjunction-screening stack. The codebase already
covers the three things commercial space operators buy first:

1. **A defensible, explainable conjunction result** — SGP4 propagation, KD-tree
   screening, TCA/miss distance, relative velocity, simplified Pc and a risk
   score, all exportable as a CCSDS-style CDM (JSON/PDF).
2. **Operational workflow** — persistent screening history, anomaly/maneuver
   detection, operator watchlists, CSV exports, audit logs and metrics.
3. **Deployment sovereignty** — no runtime external API calls, read-only
   containers, non-root execution and a cached CelesTrak catalogue. This is the
   single hardest requirement for defence, civil and regulated customers.

The product is not yet a complete SaaS. It is a **strong technical core that can
be sold today as an on-premise/air-gapped appliance** and evolved into a
multi-tenant managed service. The recommended wedge is **commercial LEO
constellation operators and their insurers**, with a defence/civil fallback.

## 2. Target segments and buying triggers

| Segment | Primary pain | Buying trigger | Willingness to pay |
| --- | --- | --- | --- |
| Commercial LEO constellations (Starlink-class, smallsat fleets) | Too many CDMs, limited analyst headcount, need prioritisation | New launch, insurance renewal, close approach > 1e-4 | High |
| Satellite insurers / reinsurance | Portfolio loss exposure, auditability | Renewal, major claim, regulator request | High |
| Civil space agencies / SSA centres | Sovereign capability, data control | National SSA programme, air-gap mandate | Medium-high |
| Defence / intelligence | Air-gapped, no foreign dependency, accreditation | Programme of record, exercise | High but long cycle |
| Launch providers / range safety | Screening during launch campaigns | Campaign schedule | Medium |
| Academia / research | Reproducible, low-cost analysis | Grant, publication | Low (use community edition) |

**Beachhead:** 20–200 satellite commercial operators in LEO. They feel conjunction
pain daily, have software budgets, and can buy an on-prem appliance without a
multi-year accreditation cycle.

## 3. Competitive landscape

| Competitor | Strength | Gap this product exploits |
| --- | --- | --- |
| Space-Track / CelesTrak (US gov) | Free authoritative TLEs | No workflow, no air-gap appliance, no SLA |
| LeoLabs | Radar + SSA data, commercial SaaS | Data dependency, cloud-only, expensive |
| Slingshot Aerospace | Analytics + space domain data | Cloud-centric, opaque pricing |
| ExoAnalytic Solutions | Optical network + SSA | Sensor capex, integration effort |
| ESA / EU SSA | Sovereign European capability | Region-specific, not a product |
| Open-source (Orekit, Basilisk, Skyfield) | Flexibility | Requires a team to integrate and operate |

**Positioning:** “The air-gapped conjunction appliance that runs on your
hardware, with your data, and produces an auditable CDM in under a second.”
Compete on **sovereignty + explainability + time-to-value**, not on sensor data
volume.

## 4. Differentiators that are already in the code

- **Zero runtime external dependencies** — the only network step is the explicit
  TLE cache refresh. This is a procurement requirement, not a nice-to-have.
- **Deterministic, reproducible results** — fixed SGP4/TLE inputs, versioned
  cache keys, persisted screening IDs and audit logs.
- **Explainable risk** — every anomaly carries measured deltas and a
  human-readable reason; every conjunction carries geometry and Pc assumptions.
- **Operator workflow** — watchlists, history, screening comparison, CSV/PDF/CDM
exports, batch CDM ZIPs, Prometheus metrics and a filterable audit trail.
- **Security and evidence** — role-based API keys (viewer/operator/admin),
detached HMAC-SHA256 signatures on CDM exports, offline entitlement tokens and
a signed batch manifest for insurer/regulator evidence packs.
- **Live operations** — server-sent events with replay (`Last-Event-ID`),
Kubernetes/Helm packaging with probes and a PodDisruptionBudget, SLO alert
rules and a soak runner that fails on error-rate/p95/5xx breaches.
- **Multi-tenant evidence** — per-tenant keys and request accounting, per-tenant
object caps, a checksummed report archive with retention, and a signed release
manifest for air-gap bundles.
- **Data confidence** — catalogue freshness/quality report, orbit-regime
  classification and stale-data warnings, so a result can be defended in an
  audit or to an insurer.
- **Performance** — cold 5×500 conjunction screen ~0.50 s and warm cache
sub-millisecond on the reference machine; 62 rps HTTP load with p95 371 ms.
- **Deployment flexibility** — Docker Compose today, Kubernetes/Helm next,
  read-only filesystem and non-root by default.

## 5. Packaging and pricing

| Edition | Target | Contents | Price (indicative) |
| --- | --- | --- | --- |
| Community | Research / evaluation | Single node, 500 objects, no watchlists, no audit export | Free |
| Pro | 1–50 satellites | 5k objects, watchlists, CSV/PDF/CDM, 1-yr updates | $15k–40k / yr |
| Enterprise | 50–500 satellites | 50k objects, SSO/RBAC, audit bundle, HA, 24×7 support | $75k–250k / yr |
| Sovereign / Air-gap | Defence / civil | On-prem appliance, source escrow, accreditation support, custom TLE feeds | $250k+ / project |

**Metering options:** per managed object, per analyst seat, or per constellation.
Air-gapped deals should be perpetual licence + annual maintenance (18–22%).
Avoid per-CDM pricing; operators hate unpredictable bills during conjunction
storms.

## 6. Go-to-market motion

1. **Design partner (0–3 months):** 2–3 commercial operators, free Pro licence
   in exchange for workflow feedback and a reference quote.
2. **Pilot (3–6 months):** 30-day paid pilot on customer hardware, success
   measured by analyst hours saved and CDM turnaround.
3. **Channel (6–12 months):** partner with SSA integrators, insurers and
   cloud-marketplace resellers (AWS/Azure private offer for the non-air-gapped
   edition).
4. **Sovereign deals (12–24 months):** team with a systems integrator for
   defence/civil tenders; the air-gap story is the differentiator.

**Sales assets needed:** one-page battlecard, 10-minute demo on a laptop,
security whitepaper, benchmark report (this repo), CDM sample pack, and a
TCO/ROI calculator (analyst hours × loaded cost).

## 7. Compliance and trust roadmap

- **Security:** SOC 2 Type II, ISO 27001, SBOM + signed images, vulnerability
  disclosure policy.
- **Export control:** ITAR/EAR classification review; separate “public” and
  “controlled” distributions.
- **Data provenance:** CelesTrak redistribution terms, TLE licence, audit of
  every catalogue refresh.
- **Model risk:** publish the Pc approximation limits and a “not for operational
  conjunction assessment” disclaimer (already in the README).
- **Accessibility/ops:** documented SLOs, runbooks, restore drills and a
  customer-facing status page.

## 8. Gaps to close before scaling

| Priority | Gap | Why it blocks deals |
| --- | --- | --- |
| P0 | SSO / OIDC federation (RBAC + per-role keys shipped) | Enterprise security review |
| P0 | Multi-tenant isolation (accounting + caps shipped) | SaaS economics |
| P0 | Backup/restore automation and HA soak evidence (Helm chart shipped) | Production SLA |
| P1 | Real covariance ingestion (CDM/OMM) | Operational credibility |
| P1 | S3-compatible archive + object-lock retention | Audit/legal hold |
| P1 | SSE replay buffer (shipped) + client reconnect UX | Analyst experience |
| P2 | Formal SLO burn-rate rules and status page (alert rules shipped) | Procurement |
| P2 | Image signing + air-gap signature verification (SBOM + manifest shipped) | Sovereign deals |

## 9. Market sizing (illustrative)

- **TAM:** global SSA/space-traffic-management software and services, low
  single-digit billions, growing with launch cadence.
- **SAM:** commercial LEO operators + insurers + civil agencies that need
  conjunction screening; mid-hundreds of millions.
- **SOM (3 years):** 20–40 paying customers at $30k–150k ACV → **$2m–6m ARR**,
  with 70–80% gross margin on the software appliance.

These are planning assumptions, not a funded forecast; validate with design
partners before building a sales plan.

## 10. 90-day execution plan

| Days | Deliverable |
| --- | --- |
| 0–30 | Security whitepaper, demo script, benchmark report, 3 design-partner conversations |
| 31–60 | RBAC + API keys, Helm chart, S3 report archival, signed CDM bundle |
| 61–90 | Paid pilot with 1–2 operators, ROI calculator, first reference quote, SOC 2 readiness assessment |

## 11. KPIs

- Time to first CDM (< 5 minutes from install)
- Analyst hours saved per week
- p95 screening latency and cache hit rate
- Pilot-to-paid conversion
- Net revenue retention and gross margin
- Number of sovereign/air-gapped deployments