import { formatGap } from "@/lib/format-time";

/** What each kind of run does, by the route that started it. */
const routes: Record<string, string> = {
  "QUESTION:settlement.v1": "Answer a settlement question",
  "EVENT:dispute.created.v1": "Answer a dispute",
  "EVENT:recurring-payment.failed.v1": "Recover a declined subscription charge",
};

export function routeWords(route: string): string {
  return routes[route] ?? route;
}

export type RunSource = { type: string; id: string };

const sources: Record<string, { page: string; name: string }> = {
  SETTLEMENT_QUESTION: { page: "settlement", name: "Settlement question" },
  RECOVERY_CASE: { page: "recovery", name: "Recovery case" },
  DISPUTE: { page: "disputes", name: "Dispute case" },
};

/** The page of what a run worked for, or null for a kind this console has no page for. */
export function runSource(source: RunSource | null): { path: string; name: string } | null {
  const known = source ? sources[source.type] : undefined;
  return source && known ? { path: `/${known.page}/${source.id}`, name: known.name } : null;
}

/** How long a run took: exact below a minute, because most runs are. */
export function durationWords(from: string, to: string): string {
  const elapsed = Math.max(0, Date.parse(to) - Date.parse(from));
  if (elapsed < 1_000) return `${elapsed} ms`;
  if (elapsed < 60_000) return `${(elapsed / 1_000).toFixed(1)} seconds`;
  return formatGap(from, to);
}

/** "classify-intent" as "Classify intent". */
export function stepWords(key: string): string {
  const words = key.replaceAll(/[-_]/g, " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
