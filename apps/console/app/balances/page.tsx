import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { Money, StateBadge } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { readBalances, readMerchantAccounts } from "@/lib/merchant-accounts";
import { requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Balances" };

/** Each account costs one more read, so a page holds few of them. */
const pageSize = 10;

export default async function BalancesPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; page?: string }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/balances", query.environment);
  const login = consoleLoginPath("/balances", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const accounts = environment ? await readMerchantAccounts(environment.id, login) : [];
  const pages = Math.max(1, Math.ceil((accounts?.length ?? 0) / pageSize));
  const current = Math.min(pages, Math.max(1, Number.parseInt(query.page ?? "1", 10) || 1));
  const shown = accounts?.slice((current - 1) * pageSize, current * pageSize) ?? [];
  const rows = await Promise.all(
    shown.map(async (account) => ({
      account,
      // The API has no balance for an account that is not active: it answers "not found".
      balances:
        environment && account.status === "ACTIVE"
          ? await readBalances(environment.id, account.id, login)
          : null,
    })),
  );
  const pageHref = (page: number) => `/balances?environment=${environment?.id}&page=${page}`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Balances</h1>
            <p>What each merchant account holds, from the ledger. Open one to settle it or change its fees.</p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        <section className="resource-panel" aria-labelledby="accounts-title">
          <div className="resource-heading">
            <div>
              <h2 id="accounts-title">Accounts</h2>
              <p className="resource-note">The default account first, then newest first</p>
            </div>
            {accounts?.length ? (
              <span className="record-count">
                {accounts.length} {accounts.length === 1 ? "account" : "accounts"}
                {pages > 1 ? `, page ${current} of ${pages}` : ""}
              </span>
            ) : null}
          </div>
          {accounts === null ? (
            <div className="callout callout-danger" role="alert">Merchant accounts are temporarily unavailable.</div>
          ) : accounts.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>{environment ? "No merchant accounts" : "No active environments"}</h3>
              <p>
                {environment
                  ? "The first account is created through the API."
                  : "Create an organisation environment before opening balances."}
              </p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable balances table">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Merchant account</th>
                    <th scope="col" className="numeric">Pending</th>
                    <th scope="col" className="numeric">Available</th>
                    <th scope="col" className="numeric">Reserved</th>
                    <th scope="col" className="numeric">Receivable</th>
                    <th scope="col" className="numeric">Payout eligible</th>
                    <th scope="col">Status</th>
                    <th scope="col">Identifier</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(({ account, balances }) => (
                    <tr key={account.id}>
                      <th scope="row">
                        <Link href={withEnvironment(`/balances/${account.id}`, environment?.id)}>{account.name}</Link>
                        {account.isDefault ? <div>Default</div> : null}
                      </th>
                      {balances ? (
                        <>
                          <td className="numeric"><Money paise={balances.pending} /></td>
                          <td className="numeric"><Money paise={balances.available} /></td>
                          <td className="numeric"><Money paise={balances.reserved} /></td>
                          <td className="numeric"><Money paise={balances.receivable} /></td>
                          <td className="numeric"><Money paise={balances.payoutEligible} /></td>
                        </>
                      ) : (
                        <td colSpan={5}>
                          {account.status === "ACTIVE" ? "Its balance is temporarily unavailable." : "Not active."}
                        </td>
                      )}
                      <td><StateBadge state={account.status} /></td>
                      <td><code>{account.id}</code></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="pagination-actions">
            {current > 1 ? (
              <Link className="button button-secondary" href={pageHref(current - 1)}>Previous page</Link>
            ) : <span />}
            {current < pages ? (
              <Link className="button button-primary" href={pageHref(current + 1)}>Next page</Link>
            ) : null}
          </div>
        </section>
      </main>
    </ConsoleShell>
  );
}
