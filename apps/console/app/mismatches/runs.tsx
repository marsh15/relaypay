import Link from "next/link";
import { StateBadge, Timestamp } from "@/components/evidence/shared";
import { mismatchCounted } from "@/lib/mismatch-types";
import { needsRole } from "@/lib/permissions";
import { RetryRun } from "./retry-run";

export type Run = {
  id: string;
  status: "PENDING" | "RUNNING" | "COMPLETED" | "FAILED";
  provider: string;
  sourceReference: string;
  periodStart: string;
  periodEnd: string;
  itemsProcessed: number;
  itemsTotal: number;
  matchedCount: number | null;
  mismatchCount: number | null;
  mismatchTypes: Record<string, number>;
  errorCode: string | null;
  createdAt: string;
  completedAt: string | null;
};

/** The API returns at most this many, newest first. */
export const runLimit = 100;
const shownRuns = 5;

/** What the runs mean for the list of mismatches: it is complete only when every run is. */
export function pendingWork(runs: Run[]): string | null {
  const failed = runs.filter((run) => run.status === "FAILED").length;
  const open = runs.filter((run) => run.status === "PENDING" || run.status === "RUNNING").length;
  const parts = [
    failed ? `${failed} ${failed === 1 ? "run" : "runs"} failed before the end` : "",
    open ? `${open} ${open === 1 ? "run has" : "runs have"} not finished` : "",
  ].filter(Boolean);
  return parts.length ? parts.join(" and ") : null;
}

function Count({ value }: { value: number | null }) {
  return <td className="count">{value === null ? "Not recorded" : value.toLocaleString("en-IN")}</td>;
}

export function ReconciliationRuns({
  runs,
  showAll,
  allHref,
  mismatchesHref,
  path,
  csrfToken,
  permitted,
}: {
  runs: Run[] | null;
  showAll: boolean;
  allHref: string;
  mismatchesHref: (runId: string) => string;
  path: string;
  csrfToken: string;
  permitted: boolean;
}) {
  // An old run that never finished still leaves the list incomplete, so it is never left out.
  const shown = runs?.filter((run, index) => showAll || index < shownRuns || run.status !== "COMPLETED") ?? [];
  const failed = runs?.some((run) => run.status === "FAILED") ?? false;
  return (
    <section className="resource-panel" aria-labelledby="runs-title">
      <div className="resource-heading">
        <div>
          <h2 id="runs-title">Reconciliation runs</h2>
          <p className="resource-note">Each imported statement is compared once, newest first</p>
        </div>
        {runs?.length ? (
          <span className="record-count">
            {shown.length < runs.length ? `${shown.length} of ` : ""}
            {runs.length >= runLimit ? `latest ${runs.length}` : runs.length}{" "}
            {runs.length === 1 ? "run" : "runs"}
          </span>
        ) : null}
      </div>
      {runs === null ? (
        <div className="callout callout-danger" role="alert">Reconciliation runs are temporarily unavailable.</div>
      ) : null}
      {runs?.length === 0 ? (
        <div className="resource-empty" role="status">
          <h3>No reconciliation runs</h3>
          <p>A run starts when a statement is imported through the API.</p>
        </div>
      ) : null}
      {shown.length ? (
        <div className="table-scroll" tabIndex={0} aria-label="Scrollable reconciliation runs table">
          <table className="operations-table">
            <thead>
              <tr>
                <th scope="col">Statement</th>
                <th scope="col">Period</th>
                <th scope="col">Status</th>
                <th scope="col" className="count">Items compared</th>
                <th scope="col" className="count">Matched</th>
                <th scope="col" className="count">Mismatches</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((run) => (
                <tr key={run.id}>
                  <th scope="row">
                    {run.sourceReference}
                    <div><code>{run.id}</code></div>
                  </th>
                  <td>
                    <Timestamp value={run.periodStart} />
                    <div>to <Timestamp value={run.periodEnd} /></div>
                  </td>
                  <td>
                    <StateBadge state={run.status} />
                    {run.errorCode ? <div><code>{run.errorCode}</code></div> : null}
                    {permitted ? (
                      <RetryRun
                        path={`${path}/${run.id}/retry`}
                        reference={run.sourceReference}
                        status={run.status}
                        csrfToken={csrfToken}
                      />
                    ) : null}
                  </td>
                  <td className="count">
                    {run.itemsProcessed.toLocaleString("en-IN")} of {run.itemsTotal.toLocaleString("en-IN")}
                  </td>
                  <Count value={run.matchedCount} />
                  <td className="count">
                    {run.mismatchCount ? (
                      <Link href={mismatchesHref(run.id)} aria-label={`${run.mismatchCount} mismatches of ${run.sourceReference}`}>
                        {run.mismatchCount.toLocaleString("en-IN")}
                      </Link>
                    ) : (
                      (run.mismatchCount ?? "Not recorded")
                    )}
                    <ul className="cell-list">
                      {Object.entries(run.mismatchTypes).map(([type, count]) => (
                        <li key={type}>{count} {mismatchCounted(type)}</li>
                      ))}
                    </ul>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {failed && !permitted ? (
        <p className="supporting-copy">Retrying a failed run {needsRole.operate}</p>
      ) : null}
      {runs && shown.length < runs.length ? (
        <p className="supporting-copy"><Link href={allHref}>Show all {runs.length} runs</Link></p>
      ) : null}
    </section>
  );
}
