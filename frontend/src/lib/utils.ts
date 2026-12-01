// Shared tiny helpers. cn() joins Tailwind class names.

export { cn } from "cn"

/** "Café" → "Cafe". */
export function stripAccents(text: string): string {
  return text.normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
}
