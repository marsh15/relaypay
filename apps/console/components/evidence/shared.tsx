import type { ReactNode } from "react";
import { formatRupees } from "@/lib/format-money";
import { formatUtc } from "@/lib/format-time";

const inked = new Set(["succeeded", "delivered", "captured", "authorized", "authorised", "refunded", "recovered", "posted", "active", "approved", "answered", "settled", "completed", "dispositioned", "submitted", "partially_refunded", "processed", "resolved", "executed", "in_effect", "paid"]);
const struck = new Set(["failed", "declined", "dead_letter", "expired", "cancelled", "canceled", "terminated", "rejected", "error", "revoked"]);

/** Ink = committed fact, pencil = provisional or ambiguous, struck = terminal failure. */
export function stateTone(state: string): "ink" | "pencil" | "struck" {
  const normalized = state.toLowerCase();
  if (inked.has(normalized)) return "ink";
  if (struck.has(normalized)) return "struck";
  return "pencil";
}

/** The words an operator reads for a state. Versions 1 and 2 of the API spell one status differently. */
export function stateLabel(state: string): string {
  return state.replaceAll("_", " ").replace(/^authorised$/i, "authorized");
}

export function StateBadge({ state }: { state: string }) {
  const normalized = state.toLowerCase();
  const tone = stateTone(state);
  return (
    <span className={`state-badge state-${tone === "ink" ? "succeeded" : normalized} tone-${tone}`}>
      <span className="state-mark" aria-hidden="true" />
      {stateLabel(state)}
    </span>
  );
}

export function EvidenceSection({
  id,
  title,
  intro,
  children,
}: {
  id: string;
  title: string;
  intro: string;
  children: ReactNode;
}) {
  return (
    <section id={id} className="evidence-section" aria-labelledby={`${id}-title`}>
      <header className="evidence-section-heading">
        <h2 id={`${id}-title`}>{title}</h2>
        <p>{intro}</p>
      </header>
      {children}
    </section>
  );
}

export function Money({ paise }: { paise: number }) {
  return (
    <span className="money" aria-label={`${paise} paise, Indian rupees ${(paise / 100).toFixed(2)}`}>
      {formatRupees(paise)}
    </span>
  );
}

export function Timestamp({ value }: { value: string }) {
  // In a narrow column the line breaks between the date and the time, never inside either.
  const text = formatUtc(value).replaceAll(" ", "\u00a0").replace(",\u00a0", ", ");
  return <time dateTime={value}>{text}</time>;
}

/** When an attempt began, and how long its answer took. */
export function AttemptTime({ from, to }: { from: string; to: string | null }) {
  const elapsed = to ? Math.max(0, Date.parse(to) - Date.parse(from)) : null;
  return (
    <span>
      <Timestamp value={from} />
      {elapsed === null ? ", no answer yet" : `, ${elapsed.toLocaleString("en-IN")}\u00a0ms`}
    </span>
  );
}

/** A whole digest: a shortened one cannot be compared or searched for. */
export function Digest({ value }: { value: string }) {
  return <code className="digest">{value}</code>;
}

/** Lists without pagination return only this many of the newest records. */
export const listLimit = 50;

export function RecordCount({ count, noun }: { count: number; noun: string }) {
  const counted = `${count} ${count === 1 ? noun.replace(/s$/, "") : noun}`;
  return <span className="record-count">{count >= listLimit ? `latest ${counted}` : counted}</span>;
}

/** Auditor's tick or query mark, drawn rather than typed. */
export function CheckMark({ ok }: { ok: boolean }) {
  return (
    <svg className={`check-mark ${ok ? "check-ok" : "check-query"}`} viewBox="0 0 16 16" aria-hidden="true">
      {ok ? <path d="M3 8.5l3.2 3L13 4.5" /> : <path d="M8 3.5v6M8 12.2v.3" />}
    </svg>
  );
}
