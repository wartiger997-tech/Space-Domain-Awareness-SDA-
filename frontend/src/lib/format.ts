export function formatUtc(value: string | null | undefined, withSeconds = true): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const iso = date.toISOString();
  return withSeconds ? iso.slice(0, 19).replace("T", " ") + " UTC" : iso.slice(0, 16).replace("T", " ");
}

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function formatProbability(value: number): string {
  if (value <= 0) return "0";
  if (value < 1e-4) return value.toExponential(2);
  return value.toFixed(6);
}

export function riskTextClass(level: string): string {
  if (level === "red") return "border-critical/40 bg-critical/10 text-critical";
  if (level === "amber") return "border-caution/40 bg-caution/10 text-caution";
  return "border-nominal/40 bg-nominal/10 text-nominal";
}

export function riskDotClass(level: string): string {
  if (level === "red") return "bg-critical";
  if (level === "amber") return "bg-caution";
  return "bg-nominal";
}