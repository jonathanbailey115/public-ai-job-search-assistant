import type { Card } from "./types";

export function when(iso: string | null | undefined): string {
  if (!iso) return "never";
  const d = new Date(iso);
  const mins = Math.round((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs} h ago`;
  const days = Math.round(hrs / 24);
  if (days < 7) return `${days} day${days === 1 ? "" : "s"} ago`;
  return d.toLocaleDateString();
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function pay(c: Pick<Card, "pay_min_hourly" | "pay_max_hourly">): string | null {
  if (c.pay_max_hourly == null) return null;
  const lo = c.pay_min_hourly ?? c.pay_max_hourly;
  const f = (n: number) => `$${n.toFixed(n % 1 ? 2 : 0)}`;
  return lo === c.pay_max_hourly ? `${f(lo)}/hr` : `${f(lo)}–${f(c.pay_max_hourly)}/hr`;
}

export function place(c: Card): string {
  switch (c.location_class) {
    case "remote":
      return c.hybrid_option ? "Remote · hybrid option" : "Remote";
    case "commutable":
      return c.commute_minutes ? `Commute ~${c.commute_minutes} min` : "Commutable";
    case "long-commute":
      return c.work_mode === "hybrid"
        ? `Hybrid · ~${c.commute_minutes} min`
        : `Long drive ~${c.commute_minutes} min`;
    default:
      return c.needs_housing ? "Summer move" : "Location";
  }
}

export const FAMILY: Record<string, string> = {
  "it-support": "IT support",
  "networking-security": "Networking / security",
  qa: "QA / testing",
  ai: "AI",
  software: "Software",
  other: "Other",
};
