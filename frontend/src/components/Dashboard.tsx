"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useState } from "react";

import AnomalyList from "@/components/AnomalyList";
import ConjunctionTable from "@/components/ConjunctionTable";
import StatCards from "@/components/StatCards";
import TimeScrubber from "@/components/TimeScrubber";
import { apiFetch, downloadReport } from "@/lib/api";
import { formatNumber, formatProbability, formatUtc } from "@/lib/format";
import type {
  AnomalyResponse,
  CatalogSummary,
  Conjunction,
  ConjunctionResponse,
  DashboardSummary,
  PropagationResponse,
} from "@/lib/types";

const EarthScene = dynamic(() => import("@/components/EarthScene"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center text-[11px] text-slate-500">
      initialising orbital viewport…
    </div>
  ),
});

const DEFAULT_PRIMARY_IDS = [25544, 20580, 44714, 43013, 40697];

export default function Dashboard() {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [catalogue, setCatalogue] = useState<CatalogSummary | null>(null);
  const [conjunctions, setConjunctions] = useState<Conjunction[]>([]);
  const [anomalies, setAnomalies] = useState<AnomalyResponse["anomalies"]>([]);
  const [propagation, setPropagation] = useState<PropagationResponse | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [timeIndex, setTimeIndex] = useState(0);
  const [speed, setSpeed] = useState(10);
  const [playing, setPlaying] = useState(true);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [summaryData, catalogueData, anomalyData, conjunctionData] = await Promise.all([
        apiFetch<DashboardSummary>("/api/summary"),
        apiFetch<CatalogSummary>("/api/catalog/summary"),
        apiFetch<AnomalyResponse>("/api/anomalies/detect", { method: "POST" }),
        apiFetch<ConjunctionResponse>("/api/conjunctions/screen", {
          method: "POST",
          body: JSON.stringify({
            primary_ids: DEFAULT_PRIMARY_IDS,
            secondary_group: "debris",
            start: new Date().toISOString(),
            duration_hours: 72,
            coarse_step_seconds: 30,
            fine_step_seconds: 1,
            miss_threshold_km: 5,
            max_results: 200,
          }),
        }),
      ]);

      const ranked = [...conjunctionData.conjunctions].sort(
        (a, b) => b.risk_score - a.risk_score || a.tca.localeCompare(b.tca),
      );
      const primaryIds = Array.from(new Set(ranked.map((item) => item.primary_norad_id)));
      const secondaryIds = ranked.slice(0, 20).map((item) => item.secondary_norad_id);
      const propagationIds = Array.from(new Set([...primaryIds, ...secondaryIds])).slice(0, 80);
      const propagationData = await apiFetch<PropagationResponse>("/api/propagate", {
        method: "POST",
        body: JSON.stringify({
          norad_ids: propagationIds.length > 0 ? propagationIds : DEFAULT_PRIMARY_IDS.slice(0, 2),
          start: new Date().toISOString(),
          duration_hours: 24,
          step_seconds: 60,
          frame: "ECEF",
        }),
      });

      setSummary(summaryData);
      setCatalogue(catalogueData);
      setAnomalies(anomalyData.anomalies);
      setConjunctions(ranked);
      setPropagation(propagationData);
      setSelectedId(ranked[0]?.conjunction_id ?? null);
      setTimeIndex(0);
      setPlaying(true);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!playing || !propagation || propagation.times.length < 2) return;
    const timer = window.setInterval(() => {
      setTimeIndex((previous) => {
        const next = previous + speed / 10;
        return next >= propagation.times.length ? 0 : next;
      });
    }, 100);
    return () => window.clearInterval(timer);
  }, [playing, propagation, speed]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 3500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const selected = useMemo(
    () => conjunctions.find((item) => item.conjunction_id === selectedId) ?? null,
    [conjunctions, selectedId],
  );

  const handleSelect = (conjunction: Conjunction) => {
    setSelectedId(conjunction.conjunction_id);
    if (propagation) {
      const target = new Date(conjunction.tca).getTime();
      let bestIndex = 0;
      let bestDelta = Number.POSITIVE_INFINITY;
      propagation.times.forEach((time, index) => {
        const delta = Math.abs(new Date(time).getTime() - target);
        if (delta < bestDelta) {
          bestDelta = delta;
          bestIndex = index;
        }
      });
      setTimeIndex(bestIndex);
      setPlaying(false);
    }
  };

  const handleExport = async (id: string, format: "json" | "pdf") => {
    try {
      await downloadReport(id, format);
      setToast(`Exported ${id}.${format}`);
    } catch (caught) {
      setToast(caught instanceof Error ? caught.message : "Export failed");
    }
  };

  return (
    <main className="mx-auto max-w-[1600px] px-3 py-4 sm:px-5">
      <header className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold tracking-tight text-slate-100 sm:text-2xl">
              SPACE DOMAIN AWARENESS
            </h1>
            <span className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[9px] uppercase tracking-[0.18em] text-emerald-300">
              air-gapped
            </span>
            <span className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 text-[9px] uppercase tracking-[0.18em] text-sky-300">
              sgp4
            </span>
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            Orbital conjunction screening · {catalogue ? formatNumber(catalogue.total_objects, 0) : "—"} cached
            objects · no runtime external API calls
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="mono hidden text-[10px] text-slate-500 sm:inline">
            {summary ? `generated ${formatUtc(summary.generated_at)}` : "initialising"}
          </span>
          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-[11px] text-slate-300 hover:border-sky-500 hover:text-sky-300 disabled:opacity-50"
          >
            {loading ? "SCREENING…" : "RE-SCREEN"}
          </button>
        </div>
      </header>

      {error && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-[11px] text-red-300">
          <span>Backend error: {error}</span>
          <button type="button" onClick={() => void loadAll()} className="underline">
            retry
          </button>
        </div>
      )}

      <StatCards summary={summary} catalogue={catalogue} />

      <div className="mt-3 grid gap-3 xl:grid-cols-[minmax(0,1.65fr)_minmax(320px,0.85fr)]">
        <section className="panel relative flex min-h-[560px] flex-col overflow-hidden">
          <div className="panel-header">
            <div>
              <h2 className="text-sm font-semibold tracking-wide text-slate-200">3D ORBITAL OPERATIONS</h2>
              <p className="mt-0.5 text-[11px] text-slate-500">
                ECEF viewport · {propagation?.objects.length ?? 0} propagated objects · drag to rotate
              </p>
            </div>
            <div className="mono flex items-center gap-3 text-[9px] text-slate-500">
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-nominal" /> nominal
              </span>
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-caution" /> maneuver
              </span>
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-critical" /> conjunction
              </span>
            </div>
          </div>

          <div className="scanline relative min-h-[420px] flex-1">
            <EarthScene
              propagation={propagation}
              conjunctions={conjunctions}
              anomalies={anomalies}
              timeIndex={timeIndex}
              focus={selected}
            />
            {loading && (
              <div className="absolute inset-0 flex items-center justify-center bg-slate-950/60 text-[11px] text-slate-400">
                propagating catalogue and screening conjunctions…
              </div>
            )}
            {selected && (
              <div className="absolute left-3 top-3 max-w-[260px] rounded-lg border border-slate-700 bg-slate-950/85 p-2.5 text-[10px] backdrop-blur">
                <p className="text-[9px] uppercase tracking-[0.16em] text-slate-500">focused conjunction</p>
                <p className="mt-1 truncate text-slate-200">{selected.primary_name}</p>
                <p className="truncate text-slate-400">vs {selected.secondary_name}</p>
                <p className="mono mt-1 text-slate-500">
                  {formatNumber(selected.miss_distance_km, 3)} km · {formatUtc(selected.tca)}
                </p>
              </div>
            )}
          </div>

          <TimeScrubber
            times={propagation?.times ?? []}
            index={timeIndex}
            onIndexChange={(index) => {
              setTimeIndex(index);
              setPlaying(false);
            }}
            speed={speed}
            onSpeedChange={setSpeed}
            playing={playing}
            onPlayingChange={setPlaying}
          />
        </section>

        <div className="flex min-h-0 flex-col gap-3">
          <AnomalyList anomalies={anomalies} />

          <section className="panel p-4">
            <h2 className="text-sm font-semibold tracking-wide text-slate-200">SELECTED EVENT</h2>
            {selected ? (
              <div className="mt-3 space-y-2 text-[11px]">
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">Risk</span>
                  <span
                    className={`mono rounded border px-2 py-0.5 text-[10px] uppercase ${
                      selected.risk_level === "red"
                        ? "border-critical/40 bg-critical/10 text-critical"
                        : selected.risk_level === "amber"
                          ? "border-caution/40 bg-caution/10 text-caution"
                          : "border-nominal/40 bg-nominal/10 text-nominal"
                    }`}
                  >
                    {selected.risk_level} · {selected.risk_score}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">TCA</span>
                  <span className="mono text-slate-300">{formatUtc(selected.tca)}</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">Miss distance</span>
                  <span className="mono text-slate-300">{formatNumber(selected.miss_distance_km, 4)} km</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">Relative velocity</span>
                  <span className="mono text-slate-300">
                    {formatNumber(selected.relative_velocity_km_s, 4)} km/s
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">Probability of collision</span>
                  <span className="mono text-slate-300">{formatProbability(selected.probability_of_collision)}</span>
                </div>
                {selected.b_plane_components_km && (
                  <div className="flex items-center justify-between">
                    <span className="text-slate-500">B-plane e1 / e2</span>
                    <span className="mono text-slate-300">
                      {formatNumber(selected.b_plane_components_km.e1_km ?? 0, 3)} /{" "}
                      {formatNumber(selected.b_plane_components_km.e2_km ?? 0, 3)} km
                    </span>
                  </div>
                )}
                <div className="flex gap-2 pt-2">
                  <button
                    type="button"
                    onClick={() => void handleExport(selected.conjunction_id, "json")}
                    className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-[10px] text-slate-300 hover:border-sky-500 hover:text-sky-300"
                  >
                    EXPORT CDM JSON
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleExport(selected.conjunction_id, "pdf")}
                    className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-[10px] text-slate-300 hover:border-sky-500 hover:text-sky-300"
                  >
                    EXPORT CDM PDF
                  </button>
                </div>
              </div>
            ) : (
              <p className="mt-3 text-[11px] text-slate-500">Select a conjunction row to inspect and export it.</p>
            )}
          </section>
        </div>
      </div>

      <div className="mt-3">
        <ConjunctionTable
          conjunctions={conjunctions}
          selectedId={selectedId}
          onSelect={handleSelect}
          onExport={(id, format) => void handleExport(id, format)}
        />
      </div>

      <footer className="mono mt-4 flex flex-wrap items-center justify-between gap-2 text-[9px] text-slate-600">
        <span>SDA Orbital Conjunction Analyzer · SGP4 · KD-tree screening · simplified Pc</span>
        <span className="flex flex-wrap items-center gap-3">
          <a className="hover:text-sky-400" href="/api/conjunctions/export.csv">
            CSV EXPORT
          </a>
          <a className="hover:text-sky-400" href="/api/metrics/prometheus">
            PROMETHEUS
          </a>
          <a className="hover:text-sky-400" href="/api/watchlists">
            WATCHLISTS
          </a>
          {catalogue?.fetched_at ? `TLE cache ${formatUtc(catalogue.fetched_at)}` : "TLE cache unavailable"}
        </span>
      </footer>

      {toast && (
        <div className="fixed bottom-4 right-4 z-50 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-[11px] text-slate-200 shadow-xl">
          {toast}
        </div>
      )}
    </main>
  );
}