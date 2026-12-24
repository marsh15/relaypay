"use client";

import { useState } from "react";
import { CheckMark } from "@/components/evidence/shared";
import { ScopedLink } from "@/components/scoped-link";
import { needsRole } from "@/lib/permissions";
import type { ApiError, ScenarioResult } from "@/lib/types";

const expectedAssertions = [
  ["providerEffects", "One provider capture effect", 1],
  ["captures", "One local capture", 1],
  ["journals", "One balanced journal", 1],
  ["events", "One immutable event", 1],
  ["deliveries", "One acknowledged webhook", 1],
  ["attachedKeys", "Two capture keys attached", 2],
  ["stableReplay", "Both keys replayed identical terminal bytes", true],
] as const;

async function pollScenario(initial: ScenarioResult): Promise<ScenarioResult> {
  let current = initial;
  for (let attempt = 0; attempt < 8 && current.status === "RUNNING"; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, Math.min(4000, 500 * 2 ** attempt)));
    const response = await fetch(`/backend/api/demo/scenarios/${current.scenario_run_id}`);
    if (!response.ok) throw new Error("Scenario progress is temporarily unavailable.");
    current = (await response.json()) as ScenarioResult;
  }
  return current;
}

export function ScenarioLab({ csrfToken, permitted }: { csrfToken: string; permitted: boolean }) {
  const [result, setResult] = useState<ScenarioResult | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runScenario() {
    setPending(true);
    setError(null);
    setResult(null);
    try {
      const response = await fetch("/backend/api/demo/scenarios", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
        body: JSON.stringify({ scenarioType: "LOST_CAPTURE_RESPONSE" }),
      });
      if (!response.ok) {
        const payload = (await response.json()) as ApiError;
        throw new Error(payload.error?.message ?? "The scenario could not start.");
      }
      setResult(await pollScenario((await response.json()) as ScenarioResult));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The scenario could not complete.");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="lab-grid">
      <section className="scenario-panel" aria-labelledby="scenario-title">
        <div>
          <h2 id="scenario-title">Lost capture response</h2>
          <p>
            The provider commits one capture, then RelayPay receives no usable response. Recovery
            must query the stable key—never repeat the mutation—and finalize exactly once.
          </p>
        </div>
        <dl className="scenario-facts">
          <div>
            <dt>Injected fault</dt>
            <dd>One mutation response is lost</dd>
          </div>
          <div>
            <dt>Expected recovery</dt>
            <dd>Status-only provider lookup</dd>
          </div>
          <div>
            <dt>Financial claim</dt>
            <dd>One local effect and balanced journal</dd>
          </div>
        </dl>
        <button className="button button-primary" type="button" onClick={runScenario} disabled={pending || !permitted}>
          {pending ? "Running proof…" : "Run lost-response scenario"}
        </button>
        {permitted ? null : <p className="supporting-copy">Running the scenario {needsRole.administer}</p>}
        <p className="synthetic-inline">Always runs in the TEST environment with generated INR data. No external payment rail.</p>
      </section>

      <section className="proof-panel" aria-labelledby="proof-title" aria-busy={pending}>
        <div className="proof-heading">
          <div>
            <h2 id="proof-title">Run proof</h2>
          </div>
          <span
            className={`state-badge state-${result?.status.toLowerCase() ?? "idle"} tone-${result?.status === "SUCCEEDED" ? "ink" : "pencil"}`}
          >
            <span className="state-mark" aria-hidden="true" />
            {pending ? "In progress" : result?.status.replaceAll("_", " ") ?? "Ready"}
          </span>
        </div>
        {error ? (
          <div className="callout callout-danger" role="alert">
            <strong>Scenario needs inspection.</strong>
            <span>{error} Known committed state has not been labelled failed.</span>
          </div>
        ) : null}
        {!result && !pending ? (
          <div className="proof-empty">
            <p>Run the scenario to populate the causal timeline and invariant assertions.</p>
          </div>
        ) : null}
        {pending ? <ScenarioSkeleton /> : null}
        {result ? <ScenarioProof result={result} /> : null}
      </section>
    </div>
  );
}

function ScenarioSkeleton() {
  return (
    <div className="scenario-skeleton" role="status" aria-label="Running lost-response scenario">
      <p>Creating payment and injecting one lost response…</p>
      <div />
      <div />
      <div />
    </div>
  );
}

function ScenarioProof({ result }: { result: ScenarioResult }) {
  const asserted = Object.keys(result.assertions).length > 0;
  return (
    <div className="scenario-proof">
      <ol className="stepper" aria-label="Scenario progress">
        {result.steps.map((step) => (
          <li key={step.key}>
            <span className="step-marker" aria-hidden="true">
              <CheckMark ok={step.status === "COMPLETE"} />
            </span>
            <span>
              {step.label}
              {step.status === "COMPLETE" ? "" : " (not completed)"}
            </span>
          </li>
        ))}
      </ol>
      {asserted ? (
        <div className="assertion-list" aria-label="Verified invariants">
          {expectedAssertions.map(([key, label, expected]) => {
            const matches = result.assertions[key] === expected;
            return (
              <div className={`assertion-row ${matches ? "" : "assertion-mismatch"}`} key={key}>
                <span className="assertion-icon" aria-hidden="true">
                  <CheckMark ok={matches} />
                </span>
                <span>{label}</span>
                <code>{String(result.assertions[key])}</code>
                <span className="sr-only">
                  Observed {String(result.assertions[key])}; expected {expected}
                </span>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="callout callout-danger" role="alert">
          <strong>No invariants were verified.</strong>
          <span>
            {result.status === "RUNNING"
              ? "The run has not finished yet."
              : <>The run stopped with <code>{result.safe_error_code ?? "no recorded error code"}</code>.</>}{" "}
            Known committed state has not been labelled failed.
          </span>
        </div>
      )}
      <dl className="correlation-strip">
        <div>
          <dt>Correlation</dt>
          <dd>{result.correlation_id}</dd>
        </div>
        <div>
          <dt>Event digest</dt>
          <dd>{result.assertions.eventSha256 ?? "Not recorded"}</dd>
        </div>
      </dl>
      {result.payment_intent_id ? (
        <ScopedLink className="button button-primary" href={`/payments/${result.payment_intent_id}`}>
          Inspect payment evidence
        </ScopedLink>
      ) : null}
      <p className="sr-only" aria-live="polite">
        {result.status === "SUCCEEDED" ? "Lost-response scenario verified successfully" : ""}
      </p>
    </div>
  );
}
