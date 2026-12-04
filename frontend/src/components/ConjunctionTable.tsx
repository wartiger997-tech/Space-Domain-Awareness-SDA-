"use client";

import { useMemo, useState } from "react";

import { formatNumber, formatProbability, formatUtc, riskDotClass, riskTextClass } from "@/lib/format";
import type { Conjunction } from "@/lib/types";

interface Props {
  conjunctions: Conjunction[];
  selectedId: string | null;
  onSelect: (conjunction: Conjunction) => void;
  onExport: (id: string, format: "json" | "pdf") => void;
}

type SortMode = "tca" | "risk";

export default function ConjunctionTable({ conjunctions, selectedId, onSelect, onExport }: Props) {
  const [sortMode, setSortMode] = useState<SortMode>("tca");

  const rows = useMemo(() => {
    const copy = [...conjunctions];
    if (sortMode === "risk") {
      copy.sort((a, b) => b.risk_score - a.risk_score || a.tca.localeCompare(b.tca));
    } else {
      copy.sort((a, b) => a.tca.localeCompare(b.tca) || b.risk_score - a.risk_score);
    }
    return copy;
  }, [conjunctions, sortMode]);

  return (
    <section className="panel overflow-hidden">
      <div className="panel-header">
        <div>
          <h2 className="text-sm font-semibold tracking-wide text-slate-200">CONJUNCTION ALERT TABLE</h2>
          <p className="mt-0.5 text-[11px] text-slate-500">
            {rows.length} candidate{rows.length === 1 ? "" : "s"} · click a row to focus the 3D camera
          </p>
        </div>
        <div className="flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-950/70 p-1 text-[11px]">
          <button
            type="button"
            onClick={() => setSortMode("tca")}
            className={`rounded px-2 py-1 ${sortMode === "tca" ? "bg-sky-500/20 text-sky-300" : "text-slate-400"}`}
          >
            TCA
          </button>
          <button
            type="button"
            onClick={() => setSortMode("risk")}
            className={`rounded px-2 py-1 ${sortMode === "risk" ? "bg-sky-500/20 text-sky-300" : "text-slate-400"}`}
          >
            RISK
          </button>
        </div>
      </div>

      <div className="max-h-[420px] overflow-auto">
        <table className="w-full min-w-[900px] border-collapse text-left text-[11px]">
          <thead className="sticky top-0 z-10 bg-slate-950/95 text-slate-500">
            <tr className="[&>th]:whitespace-nowrap [&>th]:px-3 [&>th]:py-2 [&>th]:font-medium">
              <th>Risk</th>
              <th>TCA (UTC)</th>
              <th>Primary asset</th>
              <th>Secondary object</th>
              <th className="text-right">Miss (km)</th>
              <th className="text-right">Rel vel (km/s)</th>
              <th className="text-right">B-plane e1/e2 (km)</th>
              <th className="text-right">Pc</th>
              <th className="text-right">Export</th>
            </tr>
          </thead>
          <tbody className="mono">
            {rows.map((item) => {
              const selected = item.conjunction_id === selectedId;
              return (
                <tr
                  key={item.conjunction_id}
                  onClick={() => onSelect(item)}
                  className={`cursor-pointer border-t border-slate-800/70 transition-colors [&>td]:px-3 [&>td]:py-2 ${
                    selected ? "bg-sky-500/10" : "hover:bg-slate-800/40"
                  }`}
                >
                  <td>
                    <span
                      className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[10px] uppercase ${riskTextClass(
                        item.risk_level,
                      )}`}
                    >
                      <span className={`h-1.5 w-1.5 rounded-full ${riskDotClass(item.risk_level)}`} />
                      {item.risk_level}
                    </span>
                  </td>
                  <td className="whitespace-nowrap text-slate-300">{formatUtc(item.tca)}</td>
                  <td className="max-w-[180px] truncate text-slate-200" title={item.primary_name}>
                    {item.primary_name}
                  </td>
                  <td className="max-w-[180px] truncate text-slate-400" title={item.secondary_name}>
                    {item.secondary_name}
                  </td>
                  <td className={`text-right ${item.miss_distance_km < 5 ? "text-critical" : "text-slate-300"}`}>
                    {formatNumber(item.miss_distance_km, 3)}
                  </td>
                  <td className="text-right text-slate-400">{formatNumber(item.relative_velocity_km_s, 3)}</td>
                  <td className="text-right text-slate-500">
                    {item.b_plane_components_km
                      ? `${formatNumber(item.b_plane_components_km.e1_km ?? 0, 2)} / ${formatNumber(
                          item.b_plane_components_km.e2_km ?? 0,
                          2,
                        )}`
                      : "—"}
                  </td>
                  <td className="text-right text-slate-400">{formatProbability(item.probability_of_collision)}</td>
                  <td className="text-right">
                    <div className="flex justify-end gap-1">
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          onExport(item.conjunction_id, "json");
                        }}
                        className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-sky-500 hover:text-sky-300"
                      >
                        JSON
                      </button>
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          onExport(item.conjunction_id, "pdf");
                        }}
                        className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-sky-500 hover:text-sky-300"
                      >
                        PDF
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
            {rows.length === 0 && (
              <tr>
                <td colSpan={9} className="px-3 py-10 text-center text-slate-500">
                  No conjunction candidates in the current screening window.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}