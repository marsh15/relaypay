"use client";

import { useState } from "react";
import { flushSync } from "react-dom";
import { tooLong } from "@/components/casework/limits";
import { dispositions } from "@/components/casework/risk";
import { useCommand } from "@/components/casework/use-command";

const longestNote = 2_000;

/** What is wrong with a required text, or null. */
function noteProblem(note: string, missing: string): string | null {
  return note.trim() ? tooLong(note, longestNote) : missing;
}

export function EscalationDecision({ path, csrfToken }: { path: string; csrfToken: string }) {
  const { busy, send, answer } = useCommand(csrfToken);
  const [disposition, setDisposition] = useState("");
  const [note, setNote] = useState("");
  const [problems, setProblems] = useState<{ disposition?: string; note?: string }>({});

  function decide(form: HTMLFormElement) {
    const wrongNote = noteProblem(note, "Write the reason. The decision is not recorded without one.");
    const found = {
      ...(disposition ? {} : { disposition: "Choose a decision." }),
      ...(wrongNote ? { note: wrongNote } : {}),
    };
    flushSync(() => setProblems(found));
    const wrong = form.querySelector<HTMLElement>('[aria-invalid="true"]');
    if (wrong) wrong.focus();
    else void send(`${path}/escalation/disposition`, { disposition, note: note.trim() });
  }

  return (
    <form
      className="case-step case-form"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        decide(event.currentTarget);
      }}
    >
      <label htmlFor="risk-disposition">Decision</label>
      <select
        id="risk-disposition"
        value={disposition}
        aria-invalid={Boolean(problems.disposition)}
        aria-describedby={problems.disposition ? "risk-disposition-problem" : undefined}
        onChange={(event) => setDisposition(event.target.value)}
      >
        <option value="">Choose a decision</option>
        {Object.entries(dispositions).map(([code, words]) => <option key={code} value={code}>{words}</option>)}
      </select>
      {problems.disposition ? (
        <p className="field-error" id="risk-disposition-problem">{problems.disposition}</p>
      ) : null}
      <label htmlFor="risk-reason">Reason for the decision</label>
      <textarea
        id="risk-reason"
        rows={3}
        value={note}
        aria-invalid={Boolean(problems.note)}
        aria-describedby={problems.note ? "risk-reason-problem risk-reason-hint" : "risk-reason-hint"}
        onChange={(event) => setNote(event.target.value)}
      />
      {problems.note ? <p className="field-error" id="risk-reason-problem">{problems.note}</p> : null}
      <p className="resource-note" id="risk-reason-hint">
        A decision is final. RelayPay records it and tells nobody, so contact the merchant yourself.
      </p>
      <button className="button button-primary" type="submit" disabled={busy}>Record decision</button>
      {answer}
    </form>
  );
}

export function AnnotationForm({ path, csrfToken }: { path: string; csrfToken: string }) {
  const { busy, send, answer } = useCommand(csrfToken);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  async function add(form: HTMLFormElement) {
    const found = noteProblem(note, "Write the annotation first.");
    flushSync(() => setProblem(found));
    if (found) {
      form.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
      return;
    }
    const added = await send(
      `${path}/annotations`,
      { note: note.trim() },
      () => "Added. The findings and the score stay as they are.",
      { repeatable: true },
    );
    if (added) setNote("");
  }

  return (
    <form
      className="case-step case-form"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        void add(event.currentTarget);
      }}
    >
      <label htmlFor="risk-note">Annotation</label>
      <textarea
        id="risk-note"
        rows={2}
        value={note}
        aria-invalid={Boolean(problem)}
        aria-describedby={problem ? "risk-note-problem" : undefined}
        onChange={(event) => setNote(event.target.value)}
      />
      {problem ? <p className="field-error" id="risk-note-problem">{problem}</p> : null}
      <button className="button button-secondary" type="submit" disabled={busy}>Add annotation</button>
      {answer}
    </form>
  );
}
