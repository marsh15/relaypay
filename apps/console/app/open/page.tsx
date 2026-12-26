import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { ConsoleShell } from "@/components/console-shell";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { backendFetch } from "@/lib/server-api";
import { requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Find a record" };

/** Records with a page of their own, by the prefix of their id. */
const pages: Record<string, string> = {
  pay: "payments", jrn: "ledger", mac: "balances", mis: "mismatches", sqn: "settlement",
  rcy: "recovery", dpc: "disputes", rsk: "risk", wfr: "agents",
};

/** Opens the page that holds a record: its own, its payment's, or the payments with that reference. */
export default async function OpenRecord({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; record?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/payments", query.environment);
  const login = consoleLoginPath("/payments", query.environment);
  const { environment } = await selectEnvironment(query.environment, login);
  const record = typeof query.record === "string" ? query.record.trim() : "";
  const prefix = /^([a-z]+)_[0-9a-f]{32}$/.exec(record)?.[1];

  if (environment && prefix && pages[prefix]) {
    redirect(withEnvironment(`/${pages[prefix]}/${record}`, environment.id));
  }
  if (environment && record && !prefix) {
    redirect(`/payments?${new URLSearchParams({ environment: environment.id, merchantReference: record })}`);
  }
  const answer = environment && prefix
    ? await backendFetch(`/api/admin/v1/environments/${environment.id}/records/${record}`)
    : null;
  if (answer?.status === 401) redirect(login);
  if (answer?.ok) {
    const { paymentIntentId } = (await answer.json()) as { paymentIntentId: string };
    redirect(withEnvironment(`/payments/${paymentIntentId}`, environment?.id));
  }

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>{answer && answer.status !== 404 ? "The search did not work" : "Nothing found"}</h1>
            <p>
              {answer && answer.status !== 404
                ? "The record could not be looked up just now. Try again."
                : <>No page holds <code>{record || "that"}</code> in {environment?.name ?? "this environment"}.</>}
            </p>
          </div>
        </header>
        <p>
          The search opens payments, operations, captures, refunds, events, deliveries, journals, merchant accounts,
          mismatches, settlement questions, recovery cases, disputes, risk reviews and agent runs by their ID, and
          payments by the merchant&apos;s own reference. Payouts and their webhooks are listed under Operations. It
          looks in one environment at a time.
        </p>
        <p><Link href={withEnvironment("/payments", environment?.id)}>All payments</Link></p>
      </main>
    </ConsoleShell>
  );
}
