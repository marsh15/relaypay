import type { Metadata } from "next";
import Link from "next/link";
import { routeWords } from "@/components/casework/runs";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { listLimit, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Agent operations" };

type WorkflowRun = {
  id: string;
  status: string;
  route: string;
  tokensUsed: number;
  tokenBudget: number;
  createdAt: string;
};

export default async function AgentOperations({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/agents", query.environment);
  const login = consoleLoginPath("/agents", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const runs = environment
    ? await readList<WorkflowRun[]>(
        `/api/admin/v1/environments/${environment.id}/workflow-runs?limit=${listLimit}`,
        login,
      )
    : [];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Agent operations</h1>
            <p>
              A run is the record of one piece of work that RelayPay does by itself: answering a settlement question,
              answering a dispute or recovering a declined subscription charge. The agents follow fixed rules inside
              RelayPay and call no outside AI model. There is nothing to do here: decisions wait on the case itself.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        <section className="resource-panel" aria-labelledby="agent-queue-title">
          <div className="resource-heading">
            <div>
              <h2 id="agent-queue-title">Workflow runs</h2>
              <p className="resource-note">Newest first</p>
            </div>
            {runs ? <RecordCount count={runs.length} noun="runs" /> : null}
          </div>
          {runs === null ? (
            <div className="callout callout-danger" role="alert">Workflow runs are temporarily unavailable.</div>
          ) : runs.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No workflow runs</h3>
              <p>One starts with every settlement question, recorded dispute and declined subscription charge.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable workflow runs">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Run</th>
                    <th scope="col">Route</th>
                    <th scope="col">State</th>
                    <th scope="col">Started</th>
                    <th scope="col" className="count">Tokens, estimated</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((run) => (
                    <tr key={run.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/agents/${run.id}`, environment?.id)}>{routeWords(run.route)}</Link>
                        <div><code>{run.id}</code></div>
                      </th>
                      <td><code>{run.route}</code></td>
                      <td><StateBadge state={run.status} /></td>
                      <td><Timestamp value={run.createdAt} /></td>
                      <td className="count">
                        {run.tokensUsed.toLocaleString("en-IN")} of {run.tokenBudget.toLocaleString("en-IN")}
                      </td>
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
