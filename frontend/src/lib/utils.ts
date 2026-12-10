// Shared tiny helpers. cn() joins Tailwind class names.

export { cn } from "cn"

/** "Café" → "Cafe". */
export function stripAccents(text: string): string {
  return text.normalize("NFKD").replace(/[̀-ͯ]/g, "")
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
]

/** "2 hours ago", or "just now" under a minute. Show `fullDateTime()` beside it, in a `title`. */
export function timeAgo(iso: string, now: number = Date.now()): string {
  const seconds = Math.round((new Date(iso).getTime() - now) / 1000)
  const format = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" })
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return format.format(Math.round(seconds / size), unit)
  }
  return "just now"
}

/** "10 Dec 2026, 14:05", in the reader's own time zone. */
export function fullDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
}
