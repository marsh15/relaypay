import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { Money, StateBadge } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { permissionsFor } from "@/lib/permissions";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import { pendingWork, ReconciliationRuns, runLimit, type Run } from "./runs";

export const metadata: Metadata = { title: "Reconciliation mismatches" };

type Mismatch = {
  id: string;
  type: string;
  status: string;
  createdAt: string;
  runId: string;
  sourceReference: string;
  paymentIntentId: string | null;
  merchantReference: string | null;
  statementAmount: number | null;
  recordedAmount: number | null;
};

const statuses = ["OPEN", "ACKNOWLEDGED", "RESOLVED"] as const;
/** The API returns at most this many, newest first. */
const mismatchLimit = 500;

/** An empty list is good news only when every run finished, so say which case this is. */
function emptiness(
  runs: Run[] | null,
  status: string | undefined,
  statement: string | undefined,
): [title: string, detail: string] {
  if (runs === null) {
    return ["No mismatches to show", "The runs could not be read, so this does not mean that everything matched."];
  }
  if (runs.length === 0) {
    return ["Nothing has been compared", "No statement has been imported into this environment."];
  }
  const chosen = statement ? runs.filter((run) => run.id === statement) : runs;
  if (chosen.length === 0) {
    return ["This statement is not in the list above", "It may belong to another environment."];
  }
  const pending = pendingWork(chosen);
  if (pending) return ["No mismatches so far", `${pending}, so this does not mean that everything matched.`];
  if (status) {
    return [
      `No ${status.toLowerCase()} mismatches`,
      `${statement ? "The run" : "Every run"} finished. Mismatches with another status may exist.`,
    ];
  }
  return statement
    ? ["This statement matched", "Its run finished, and every item agrees with the RelayPay records."]
    : ["Everything matched", "Every run finished, and each statement agrees with the RelayPay records."];
}

function Amount({ paise }: { paise: number | null }) {
  return <td className="numeric">{paise === null ? "Nothing" : <Money paise={paise} />}</td>;
}

export default async function MismatchesPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; status?: QueryValue; run?: string; runs?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/mismatches", query.environment);
  const login = consoleLoginPath("/mismatches", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const status = statuses.find((item) => item === query.status);
  const admin = `/api/admin/v1/environments/${environment?.id}`;
  const filters = new URLSearchParams({ ...(status ? { status } : {}), ...(query.run ? { runId: query.run } : {}) });
  const [mismatches, runs] = environment
    ? await Promise.all([
        readList<Mismatch[]>(`${admin}/reconciliation-mismatches?${filters}`, login),
        readList<Run[]>(`${admin}/reconciliation-runs?limit=${runLimit}`, login),
      ])
    : [[], []];
  const pending = runs ? pendingWork(runs) : null;
  const [emptyTitle, emptyDetail] = emptiness(runs, status, query.run);
  const operate = permissionsFor(session.organisationRole).operate;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Reconciliation mismatches</h1>
            <p>
              Differences between provider statements and RelayPay records. Acknowledging or resolving
              one records a decision; it never changes a payment or the ledger.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        <ReconciliationRuns
          runs={runs}
          showAll={query.runs === "all"}
          allHref={`/mismatches?${new URLSearchParams({
            environment: environment?.id ?? "", ...(status ? { status } : {}), runs: "all",
          })}`}
          mismatchesHref={(run) => `/mismatches?${new URLSearchParams({ environment: environment?.id ?? "", run })}#mismatches`}
          path={`${admin}/reconciliation-runs`}
          csrfToken={session.csrfToken}
          permitted={operate}
        />
        <section id="mismatches" className="resource-panel" aria-labelledby="mismatches-title">
          <div className="resource-heading">
            <div>
              <h2 id="mismatches-title">Mismatches</h2>
              <p className="resource-note">Newest first</p>
            </div>
            <form className="environment-picker" method="get" aria-label="Filter mismatches">
              {environment ? <input type="hidden" name="environment" value={environment.id} /> : null}
              <span className="filter-field">
                <label htmlFor="status">Status</label>
                <select id="status" name="status" defaultValue={status ?? ""}>
                  <option value="">All statuses</option>
                  {statuses.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </span>
              <span className="filter-field">
                <label htmlFor="run">Statement</label>
                <select id="run" name="run" defaultValue={query.run ?? ""}>
                  <option value="">All statements</option>
                  {runs?.map((run) => <option key={run.id} value={run.id}>{run.sourceReference}</option>)}
                </select>
              </span>
              <button className="button button-secondary" type="submit">Apply filter</button>
            </form>
            {mismatches ? (
              <span className="record-count">
                {mismatches.length >= mismatchLimit ? "latest " : ""}{mismatches.length}{" "}
                {mismatches.length === 1 ? "mismatch" : "mismatches"}
              </span>
            ) : null}
          </div>
          {pending && mismatches?.length ? (
            <p className="callout callout-waiting">{pending}, so this list may be incomplete.</p>
          ) : null}
          {mismatches === null ? (
            <div className="callout callout-danger" role="alert">Mismatches are temporarily unavailable.</div>
          ) : mismatches.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>{emptyTitle}</h3>
              <p>{emptyDetail}</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable mismatches table">
              <table className="operations-table">
                <caption>Reconciliation mismatches, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Mismatch</th>
                    <th scope="col">Payment</th>
                    <th scope="col" className="numeric">Statement says</th>
                    <th scope="col" className="numeric">RelayPay says</th>
                    <th scope="col">Status</th>
                    <th scope="col">Statement</th>
                  </tr>
                </thead>
                <tbody>
                  {mismatches.map((item) => (
                    <tr key={item.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/mismatches/${item.id}`, environment?.id)}>
                          {item.type.replaceAll("_", " ")}
                        </Link>
                        <div><code>{item.id}</code></div>
                      </th>
                      <td>
                        {item.paymentIntentId ? (
                          <Link href={withEnvironment(`/payments/${item.paymentIntentId}`, environment?.id)}>
                            {item.merchantReference}
                          </Link>
                        ) : (
                          "Not known here"
                        )}
                      </td>
                      <Amount paise={item.statementAmount} />
                      <Amount paise={item.recordedAmount} />
                      <td><StateBadge state={item.status} /></td>
                      <td>{item.sourceReference}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>
    </ConsoleShell>
  );
}
