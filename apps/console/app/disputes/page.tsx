import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { listLimit, Money, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Dispute response" };

type Dispute = {
  id: string; networkDisputeId: string; reasonCode: string; amount: number;
  currency: string; status: string; dueAt: string;
};

export default async function DisputesPage({ searchParams }: { searchParams: Promise<{ environment?: QueryValue }> }) {
  const query = await searchParams;
  const session = await requireSession("/disputes", query.environment);
  const login = consoleLoginPath("/disputes", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const disputes = environment
    ? await readList<Dispute[]>(`/api/admin/v1/environments/${environment.id}/disputes?limit=${listLimit}`, login)
    : [];
  return <ConsoleShell session={session}><main id="main-content" className="page page-operations">
    <header className="operations-header"><div><h1>Dispute response</h1><p>Review evidence, revise drafts, approve exact package bytes, and submit once.</p></div>
      <form className="environment-picker" method="get"><label htmlFor="environment">Environment</label><select id="environment" name="environment" defaultValue={environment?.id}>{environments.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.type}</option>)}</select><button className="button button-secondary" type="submit">Apply scope</button></form>
    </header>
    <section className="resource-panel" aria-labelledby="dispute-queue-title"><div className="resource-heading"><div><h2 id="dispute-queue-title">Cases</h2><p className="resource-note">Newest first</p></div>{disputes ? <RecordCount count={disputes.length} noun="cases" /> : null}</div>
      {disputes === null ? <div className="callout callout-danger" role="alert">Dispute cases are temporarily unavailable.</div> : disputes.length === 0 ? <div className="resource-empty" role="status"><h3>No dispute cases</h3><p>Synthetic dispute.created.v1 events will appear here.</p></div> : <div className="table-scroll" tabIndex={0} aria-label="Scrollable dispute cases"><table className="operations-table"><thead><tr><th scope="col">Case</th><th scope="col">Reason</th><th scope="col" className="numeric">Amount</th><th scope="col">State</th><th scope="col">Due</th></tr></thead><tbody>{disputes.map((item) => <tr key={item.id}><td><Link href={`/disputes/${item.id}?environment=${environment?.id}`}>{item.networkDisputeId}</Link><div><code>{item.id}</code></div></td><td>{item.reasonCode.replaceAll("_", " ")}</td><td className="numeric"><Money paise={item.amount} /></td><td><StateBadge state={item.status} /></td><td><Timestamp value={item.dueAt} /></td></tr>)}</tbody></table></div>}
    </section>
  </main></ConsoleShell>;
}
