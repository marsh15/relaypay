import type { ReactNode } from "react";
import { Timestamp } from "@/components/evidence/shared";
import { dueWarning } from "./disputes";

/** A code as a person reads it, with the code itself beside it for a search. */
export function Coded({ code, children }: { code: string; children: ReactNode }) {
  return <>{children} <code className="case-code">{code}</code></>;
}

/** "a, b and c" */
export function joined(items: string[]): string {
  const last = items.at(-1) ?? "";
  return items.length > 1 ? `${items.slice(0, -1).join(", ")} and ${last}` : last;
}

export function counted(count: number, noun: string, plural = `${noun}s`): string {
  return `${count} ${count === 1 ? noun : plural}`;
}

export function AnswerBy({ dueAt, status }: { dueAt: string; status: string }) {
  const warning = dueWarning({ dueAt, status });
  return (
    <>
      <Timestamp value={dueAt} />
      {warning ? <div className={warning.late ? "case-late" : "case-soon"}>{warning.text}</div> : null}
    </>
  );
}

/** One line of a `case-lines` list. */
export function Line({ label, children }: { label: ReactNode; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}
