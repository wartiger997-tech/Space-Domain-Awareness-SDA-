"use client";

import { formatNumber, formatUtc, riskDotClass, riskTextClass } from "@/lib/format";
import type { Anomaly } from "@/lib/types";

export default function AnomalyList({ anomalies }: { anomalies: Anomaly[] }) {
  return (
    <section className="panel flex min-h-0 flex-col overflow-hidden">
      <div className="panel-header">
        <div>
          <h2 className="text-sm font-semibold tracking-wide text-slate-200">MANEUVER / ANOMALY FEED</h2>
          <p className="mt-0.5 text-[11px] text-slate-500">Historical vs updated TLE comparison</p>
        </div>
        <span className="mono rounded border border-slate-700 px-2 py-0.5 text-[10px] text-slate-400">
          {anomalies.length}
        </span>
      </div>
      <div className="max-h-[360px] min-h-[180px] overflow-auto p-3">
        {anomalies.length === 0 && (
          <p className="px-1 py-8 text-center text-[11px] text-slate-500">
            No maneuver signatures detected in the latest comparison.
          </p>
        )}
        <ul className="space-y-2">
          {anomalies.map((item) => (
            <li key={`${item.norad_id}-${item.detected_at}`} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-[12px] font-medium text-slate-200" title={item.name}>
                    {item.name}
                  </p>
                  <p className="mono text-[10px] text-slate-500">NORAD {item.norad_id}</p>
                </div>
                <span
                  className={`shrink-0 rounded border px-1.5 py-0.5 text-[9px] uppercase ${riskTextClass(
                    item.severity,
                  )}`}
                >
                  <span className={`mr-1 inline-block h-1.5 w-1.5 rounded-full ${riskDotClass(item.severity)}`} />
                  {item.severity}
                </span>
              </div>
              <div className="mono mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-[10px] text-slate-400">
                <span>Δi {formatNumber(item.delta_inclination_deg, 4)}°</span>
                <span>ΔSMA {formatNumber(item.delta_sma_km, 2)} km</span>
                <span>ΔRAAN {formatNumber(item.delta_raan_deg, 4)}°</span>
                <span>Δn {formatNumber(item.delta_mean_motion_percent, 4)}%</span>
              </div>
              <ul className="mt-2 space-y-0.5">
                {item.reasons.map((reason) => (
                  <li key={reason} className="text-[10px] leading-relaxed text-slate-500">
                    • {reason}
                  </li>
                ))}
              </ul>
              <p className="mono mt-2 text-[9px] text-slate-600">current epoch {formatUtc(item.current_epoch)}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}