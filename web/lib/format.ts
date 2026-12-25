// Display formatters. Intl objects are created once and reused.

const usdCompact = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  notation: "compact",
  maximumFractionDigits: 1,
});
const usdFull = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 0,
});
const int = new Intl.NumberFormat("en-US");

/** $1.2M style. Use usdExact() for a tooltip with the full amount. */
export const usd = (n: number | null | undefined) => (n == null ? "—" : usdCompact.format(n));
export const usdExact = (n: number | null | undefined) => (n == null ? "" : usdFull.format(n));

/** 12,345 */
export const num = (n: number | null | undefined) => (n == null ? "—" : int.format(n));

/** 0.9549 -> "95.5%" */
export const pct = (n: number | null | undefined) => (n == null ? "—" : `${(n * 100).toFixed(1)}%`);

/** ISO string or epoch seconds -> "2026-12-24 14:25" (local time). */
export function dt(v: string | number | null | undefined): string {
  if (v == null || v === "") return "—";
  const d = typeof v === "number" ? new Date(v * 1000) : new Date(v);
  if (isNaN(d.getTime())) return String(v); // not a date (e.g. an HTTP-date watermark is fine, others pass through)
  const p = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** "ofac_sdn,sam_exclusions" -> ["ofac_sdn", "sam_exclusions"] */
export const splitSources = (s: string | null | undefined) =>
  (s || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
