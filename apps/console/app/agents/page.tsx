import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { listLimit, RecordCount, StateBadge } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Agent operations" };

type WorkflowRun = {
  id: string;
  status: string;
  route: string;
  tokensUsed: number;
  tokenBudget: number;
  costUsedUsdMicros: number;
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
            <p>Inspect durable queues, run traces, approval waits, and dead-letter evidence.</p>
          </div>
          <form className="environment-picker" method="get">
            <label htmlFor="environment">Environment</label>
            <select id="environment" name="environment" defaultValue={environment?.id}>
              {environments.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.type}</option>)}
            </select>
            <button className="button button-secondary" type="submit">Apply scope</button>
          </form>
        </header>
        <section className="resource-panel" aria-labelledby="agent-queue-title">
          <div className="resource-heading">
            <div><h2 id="agent-queue-title">Workflow runs</h2></div>
            {runs ? <RecordCount count={runs.length} noun="runs" /> : null}
          </div>
          {runs === null ? <div className="callout callout-danger" role="alert">Workflow runs are temporarily unavailable.</div> : null}
          {runs?.length === 0 ? <div className="resource-empty" role="status"><h3>No workflow runs</h3><p>Triggered agent workflows will appear here with immutable trace evidence.</p></div> : null}
          {runs?.length ? <div className="table-scroll" tabIndex={0} aria-label="Scrollable workflow runs"><table className="operations-table"><thead><tr><th scope="col">Run</th><th scope="col">State</th><th scope="col">Route</th><th scope="col" className="numeric">Tokens used / budget</th><th scope="col" className="numeric">Cost</th></tr></thead><tbody>{runs.map((run) => <tr key={run.id}><td><Link href={`/agents/${run.id}?environment=${environment?.id}`}><code>{run.id}</code></Link></td><td><StateBadge state={run.status} /></td><td>{run.route}</td><td className="numeric">{run.tokensUsed.toLocaleString("en-IN")} / {run.tokenBudget.toLocaleString("en-IN")}</td><td className="numeric">{run.costUsedUsdMicros.toLocaleString("en-IN")} µUSD</td></tr>)}</tbody></table></div> : null}
        </section>
      </main>
    </ConsoleShell>
  );
}
