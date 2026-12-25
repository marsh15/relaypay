import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { durationWords, routeWords, runSource, stepWords, type RunSource } from "@/components/casework/runs";
import { joined } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Digest, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { locateEnvironment, readRecord, requireSession } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Agent run" };

type Step = {
  id: string;
  key: string;
  kind: string;
  status: string;
  attemptCount: number;
  completedAt: string | null;
  safeErrorCode: string | null;
};
type Run = {
  id: string;
  status: string;
  route: string;
  source: RunSource | null;
  createdAt: string;
  completedAt: string | null;
  steps: Step[];
  artifacts: Array<{ id: string; type: string; version: number; sha256: string; byteLength: number }>;
  approvals: Array<{ id: string; artifactSha256: string; status: string }>;
  deadLetters: Array<{ id: string; reasonCode: string; replayCount: number; evidence: unknown }>;
};

/** One kind of record that a run left behind. The caller leaves it out when there is none. */
function Records({ title, note, columns, children }: { title: string; note?: string; columns: ReactNode; children: ReactNode }) {
  const id = `run-${title.toLowerCase().replaceAll(" ", "-")}`;
  return (
    <section className="resource-panel" aria-labelledby={id}>
      <div className="resource-heading">
        <div>
          <h2 id={id}>{title}</h2>
          {note ? <p className="resource-note">{note}</p> : null}
        </div>
      </div>
      <div className="table-scroll" tabIndex={0} aria-label={`Scrollable ${title.toLowerCase()} table`}>
        <table className="operations-table">
          <thead><tr>{columns}</tr></thead>
          <tbody>{children}</tbody>
        </table>
      </div>
    </section>
  );
}

function StepRow({ step, runEnded }: { step: Step; runEnded: boolean }) {
  const never = step.attemptCount ? "Never" : "Never started";
  return (
    <tr>
      <th scope="row">
        {stepWords(step.key)}
        <div><code>{step.key}</code></div>
      </th>
      <td>{stepWords(step.kind)}</td>
      <td>
        <StateBadge state={step.status} />
        {step.status === "SKIPPED" ? <div className="resource-note">The run did not need it</div> : null}
      </td>
      <td className="count">{step.attemptCount}</td>
      <td>{step.completedAt ? <Timestamp value={step.completedAt} /> : runEnded ? never : "Not yet"}</td>
      <td>{step.safeErrorCode ? <code>{step.safeErrorCode}</code> : "None"}</td>
    </tr>
  );
}

export default async function AgentRunPage({
  params,
  searchParams,
}: {
  params: Promise<{ runId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ runId }, query] = await Promise.all([params, searchParams]);
  const path = `/agents/${encodeURIComponent(runId)}`;
  const session = await requireSession(path, query.environment);
  const record = (id: string) => `/api/admin/v1/environments/${id}/workflow-runs/${encodeURIComponent(runId)}`;
  const environmentId = await locateEnvironment(query.environment, path, record);
  const run = await readRecord<Run>(record(environmentId), consoleLoginPath(path, environmentId));
  const source = runSource(run.source);
  const sourceLink = source ? <Link href={withEnvironment(source.path, environmentId)}>{source.name}</Link> : null;
  const absent = [
    run.artifacts.length ? "" : "no artifacts",
    run.approvals.length ? "" : "no approvals",
    run.deadLetters.length ? "" : "no dead letters",
  ].filter(Boolean);

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/agents", environmentId)}>← Workflow runs</Link>
            <h1>{routeWords(run.route)}</h1>
            <p>
              Started <Timestamp value={run.createdAt} />
              {run.completedAt ? ` and took ${durationWords(run.createdAt, run.completedAt)}.` : ". It has not finished."}{" "}
              <StateBadge state={run.status} />
            </p>
          </div>
          <dl className="review-facts">
            <div>
              <dt>Worked for</dt>
              <dd>{sourceLink ?? "Not known"}{run.source ? <> {run.source.id}</> : null}</dd>
            </div>
            <div><dt>Run</dt><dd>{run.id}</dd></div>
            <div><dt>Route</dt><dd>{run.route}</dd></div>
          </dl>
        </header>

        {run.steps.length ? (
          <Records
            title="Steps"
            note="A model step runs fixed rules inside RelayPay, not an outside AI model"
            columns={
              <>
                <th scope="col">Step</th>
                <th scope="col">Kind</th>
                <th scope="col">State</th>
                <th scope="col" className="count">Attempts</th>
                <th scope="col">Finished</th>
                <th scope="col">Error code</th>
              </>
            }
          >
            {run.steps.map((step) => <StepRow key={step.id} step={step} runEnded={run.completedAt !== null} />)}
          </Records>
        ) : (
          <section className="resource-panel" aria-labelledby="run-steps">
            <div className="resource-heading"><div><h2 id="run-steps">Steps</h2></div></div>
            <p className="supporting-copy">
              This kind of run keeps no steps.{sourceLink ? <> What was done is on the {sourceLink}.</> : null}
            </p>
          </section>
        )}

        {run.artifacts.length ? (
          <Records
            title="Artifacts"
            note="What the run stored, never changed afterwards"
            columns={
              <>
                <th scope="col">Artifact</th>
                <th scope="col" className="count">Version</th>
                <th scope="col" className="count">Bytes</th>
                <th scope="col">SHA-256</th>
              </>
            }
          >
            {run.artifacts.map((artifact) => (
              <tr key={artifact.id}>
                <th scope="row">
                  {stepWords(artifact.type)}
                  <div><code>{artifact.id}</code></div>
                </th>
                <td className="count">{artifact.version}</td>
                <td className="count">{artifact.byteLength.toLocaleString("en-IN")}</td>
                <td><Digest value={artifact.sha256} /></td>
              </tr>
            ))}
          </Records>
        ) : null}

        {run.approvals.length ? (
          <Records
            title="Approvals"
            columns={
              <>
                <th scope="col">Approval</th>
                <th scope="col">State</th>
                <th scope="col">SHA-256 of what was put to approval</th>
              </>
            }
          >
            {run.approvals.map((approval) => (
              <tr key={approval.id}>
                <th scope="row"><code>{approval.id}</code></th>
                <td><StateBadge state={approval.status} /></td>
                <td><Digest value={approval.artifactSha256} /></td>
              </tr>
            ))}
          </Records>
        ) : null}

        {run.deadLetters.length ? (
          <Records
            title="Dead letters"
            note="What RelayPay gave up on"
            columns={
              <>
                <th scope="col">Dead letter</th>
                <th scope="col">Reason</th>
                <th scope="col" className="count">Replays</th>
                <th scope="col">Evidence</th>
              </>
            }
          >
            {run.deadLetters.map((letter) => (
              <tr key={letter.id}>
                <th scope="row"><code>{letter.id}</code></th>
                <td><code>{letter.reasonCode}</code></td>
                <td className="count">{letter.replayCount}</td>
                <td><SafeJson value={letter.evidence} label="Show the evidence" /></td>
              </tr>
            ))}
          </Records>
        ) : null}

        {absent.length ? <p className="supporting-copy">This run has {joined(absent)}.</p> : null}
        <SafeJson value={run} label="The whole run as JSON" />
      </main>
    </ConsoleShell>
  );
}
