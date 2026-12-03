"use client";

import { formatNumber } from "@/lib/format";
import type { CatalogSummary, DashboardSummary } from "@/lib/types";

interface Props {
  summary: DashboardSummary | null;
  catalogue: CatalogSummary | null;
}

function Card({
  label,
  value,
  detail,
  accent,
}: {
  label: string;
  value: string;
  detail: string;
  accent: string;
}) {
  return (
    <div className="panel relative overflow-hidden p-4">
      <div className={`absolute inset-x-0 top-0 h-0.5 ${accent}`} />
      <p className="text-[10px] uppercase tracking-[0.18em] text-slate-500">{label}</p>
      <p className="mono mt-2 text-2xl font-semibold text-slate-100">{value}</p>
      <p className="mt-1 text-[11px] text-slate-500">{detail}</p>
    </div>
  );
}

export default function StatCards({ summary, catalogue }: Props) {
  const total = catalogue?.total_objects ?? summary?.catalogue.total ?? 0;
  const conjunctions = summary?.conjunctions.count ?? 0;
  const red = summary?.conjunctions.by_risk.red ?? 0;
  const anomalies = summary?.anomalies.count ?? 0;
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Card
        label="Tracked objects"
        value={formatNumber(total, 0)}
        detail={
          catalogue
            ? `active ${catalogue.sources.active ?? 0} · starlink ${catalogue.sources.starlink ?? 0} · debris ${
                catalogue.sources.debris ?? 0
              }`
            : "loading catalogue"
        }
        accent="bg-sky-400"
      />
      <Card
        label="Conjunction candidates"
        value={formatNumber(conjunctions, 0)}
        detail={summary?.conjunctions.next_tca ? `next TCA ${summary.conjunctions.next_tca}` : "no screening yet"}
        accent="bg-amber-400"
      />
      <Card
        label="Red warnings"
        value={formatNumber(red, 0)}
        detail={red > 0 ? "miss distance < 5 km or Pc ≥ 1e-4" : "no red conjunctions"}
        accent="bg-red-500"
      />
      <Card
        label="Maneuver anomalies"
        value={formatNumber(anomalies, 0)}
        detail={anomalies > 0 ? "TLE element deltas exceed thresholds" : "catalogue stable"}
        accent="bg-violet-400"
      />
    </div>
  );
}