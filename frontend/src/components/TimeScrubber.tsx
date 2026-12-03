"use client";

import { formatUtc } from "@/lib/format";

interface Props {
  times: string[];
  index: number;
  onIndexChange: (index: number) => void;
  speed: number;
  onSpeedChange: (speed: number) => void;
  playing: boolean;
  onPlayingChange: (playing: boolean) => void;
}

const SPEEDS = [1, 10, 100, 1000];

export default function TimeScrubber({
  times,
  index,
  onIndexChange,
  speed,
  onSpeedChange,
  playing,
  onPlayingChange,
}: Props) {
  const safeIndex = Math.max(0, Math.min(Math.floor(index), Math.max(0, times.length - 1)));
  return (
    <div className="border-t border-slate-800 bg-slate-950/80 px-4 py-3">
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => onPlayingChange(!playing)}
          className="flex h-8 w-8 items-center justify-center rounded-lg border border-slate-700 bg-slate-900 text-sky-300 hover:border-sky-500"
          aria-label={playing ? "Pause" : "Play"}
        >
          {playing ? "❚❚" : "▶"}
        </button>

        <div className="mono min-w-[190px] text-[11px] text-slate-400">
          <span className="text-slate-500">T+</span> {formatUtc(times[safeIndex])}
        </div>

        <input
          type="range"
          min={0}
          max={Math.max(0, times.length - 1)}
          value={safeIndex}
          onChange={(event) => onIndexChange(Number(event.target.value))}
          className="h-1.5 min-w-[180px] flex-1 cursor-pointer appearance-none rounded-full bg-slate-800 accent-sky-400"
        />

        <div className="flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/80 p-1">
          {SPEEDS.map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => onSpeedChange(value)}
              className={`rounded px-2 py-1 text-[10px] ${
                speed === value ? "bg-sky-500/20 text-sky-300" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {value}x
            </button>
          ))}
        </div>

        <div className="mono text-[10px] text-slate-500">
          {times.length > 0 ? `${safeIndex + 1} / ${times.length}` : "no samples"}
        </div>
      </div>
    </div>
  );
}