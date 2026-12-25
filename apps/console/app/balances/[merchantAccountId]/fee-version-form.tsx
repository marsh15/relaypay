"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";
import { flushSync } from "react-dom";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { FeeRate } from "@/components/evidence/fee-terms";
import { Money, Timestamp } from "@/components/evidence/shared";
import { sendCommand } from "@/lib/console-command";
import { formatHundredths, formatPercent, parseHundredths, type FeeTerms, type FeeVersion } from "@/lib/fees";
import { formatUtc } from "@/lib/format-time";
import { FeePreview } from "./fee-preview";

const labels = {
  mdrBps: "Fee rate (%)",
  fixedPaise: "Fixed fee (₹)",
  gstBps: "GST on the fee (%)",
  minFeePaise: "Lowest fee (₹, optional)",
  maxFeePaise: "Highest fee (₹, optional)",
  effectiveFrom: "Applies from (UTC, optional)",
};
type Field = keyof typeof labels;
type Draft = Record<Field, string>;
type Problems = Partial<Record<Field, string>>;

/** The API's own limits: 100 percent, and one lakh rupees. */
const percentLimit = { most: 10_000, problem: "Enter 0 to 100, with at most two decimals." };
const rupeeLimit = { most: 10_000_000, problem: "Enter 0 to 1,00,000, with at most two decimals." };

/** A version replaces every term, so a draft starts from the terms that apply now. */
function draftFrom(terms: FeeTerms | undefined): Draft {
  const optional = (value: number | null | undefined) => (value == null ? "" : formatHundredths(value));
  return {
    mdrBps: optional(terms?.mdrBps),
    fixedPaise: formatHundredths(terms?.fixedPaise ?? 0),
    gstBps: formatHundredths(terms?.gstBps ?? 1_800),
    minFeePaise: optional(terms?.minFeePaise),
    maxFeePaise: optional(terms?.maxFeePaise),
    effectiveFrom: "",
  };
}

function readTerms(draft: Draft): { terms: FeeTerms; problems: Problems } {
  const problems: Problems = {};
  function read(field: Field, { most, problem }: typeof percentLimit): number {
    const value = parseHundredths(draft[field]);
    if (value !== null && value <= most) return value;
    problems[field] = problem;
    return 0;
  }
  const terms = {
    mdrBps: read("mdrBps", percentLimit),
    fixedPaise: read("fixedPaise", rupeeLimit),
    gstBps: read("gstBps", percentLimit),
    minFeePaise: draft.minFeePaise.trim() ? read("minFeePaise", rupeeLimit) : null,
    maxFeePaise: draft.maxFeePaise.trim() ? read("maxFeePaise", rupeeLimit) : null,
  };
  if (terms.minFeePaise !== null && terms.maxFeePaise !== null && terms.minFeePaise > terms.maxFeePaise) {
    problems.maxFeePaise ??= "This is below the lowest fee.";
  }
  return { terms, problems };
}

export function FeeVersionForm({
  accountPath,
  csrfToken,
  current,
}: {
  accountPath: string;
  csrfToken: string;
  current: FeeVersion | undefined;
}) {
  const router = useRouter();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [draft, setDraft] = useState(() => draftFrom(current));
  const [reported, setReported] = useState<Problems>({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const { terms, problems } = readTerms(draft);
  const starts = draft.effectiveFrom ? `${draft.effectiveFrom}Z` : null;

  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const start = form.elements.namedItem("effectiveFrom") as HTMLInputElement;
    const found = { ...problems };
    // A half-typed time reads as empty, and an empty one means now.
    if (start.validity.badInput) found.effectiveFrom = "Enter a date and a time, or clear both.";
    else if (starts && Date.parse(starts) < Date.now()) found.effectiveFrom = "This time has passed.";
    flushSync(() => {
      setReported(found);
      setMessage("");
    });
    const [wrong] = Object.keys(labels).filter((name) => name in found);
    if (wrong) (form.elements.namedItem(wrong) as HTMLInputElement).focus();
    else dialogRef.current?.showModal();
  }

  async function add() {
    setBusy(true);
    const result = await sendCommand<{ version: number; effectiveFrom: string }>(
      `${accountPath}/fee-schedules`,
      csrfToken,
      { ...terms, effectiveFrom: starts },
      { repeatable: true },
    );
    setBusy(false);
    dialogRef.current?.close();
    setMessage(
      result.ok
        ? `Version ${result.value.version} added. It applies from ${formatUtc(result.value.effectiveFrom)}.`
        : result.message,
    );
    if (result.ok) router.refresh();
  }

  return (
    <form className="fee-form" noValidate onSubmit={review}>
      <div className="field-grid">
        {(Object.keys(labels) as Field[]).map((name) => (
          <div key={name}>
            <label htmlFor={`fee-${name}`}>{labels[name]}</label>
            <input
              id={`fee-${name}`}
              name={name}
              type={name === "effectiveFrom" ? "datetime-local" : "text"}
              inputMode="decimal"
              autoComplete="off"
              value={draft[name]}
              aria-invalid={name in reported}
              aria-describedby={name in reported ? `fee-${name}-error` : undefined}
              onChange={(event) => setDraft({ ...draft, [name]: event.target.value })}
            />
            {name in reported ? <p className="field-error" id={`fee-${name}-error`}>{reported[name]}</p> : null}
          </div>
        ))}
      </div>
      <FeePreview
        versions={[
          ...(current ? [{ label: `Version ${current.version}, now`, terms: current }] : []),
          { label: "New version", terms: Object.keys(problems).length ? null : terms },
        ]}
      />
      <button className="button button-primary" type="submit" disabled={busy}>Add fee version</button>
      <p role="status">{message}</p>
      <ConfirmDialog
        dialogRef={dialogRef}
        title="Add this fee version?"
        confirmLabel="Confirm version"
        busyLabel="Adding…"
        busy={busy}
        onConfirm={() => void add()}
      >
        <p>
          Captures will pay <FeeRate terms={terms} />
          {terms.minFeePaise === null ? null : <>, at least <Money paise={terms.minFeePaise} /></>}
          {terms.maxFeePaise === null ? null : <>, at most <Money paise={terms.maxFeePaise} /></>}, plus{" "}
          {formatPercent(terms.gstBps)} GST on that fee, from {starts ? <Timestamp value={starts} /> : "now"}.
        </p>
        <p>A version cannot be edited or removed. Only a later one can replace it.</p>
      </ConfirmDialog>
    </form>
  );
}
