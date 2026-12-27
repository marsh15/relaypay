import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { ConsoleShell } from "@/components/console-shell";
import { FeeLimits, FeeRate } from "@/components/evidence/fee-terms";
import { Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { formatPercent, type FeeVersion } from "@/lib/fees";
import { readBalances, readMerchantAccounts, type Balances } from "@/lib/merchant-accounts";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { locateEnvironment, readList, requireSession } from "@/lib/server-reads";
import type { ListPage } from "@/lib/types";
import { FeeVersionForm } from "./fee-version-form";
import { SettleBalance } from "./settle-balance";
import { BalanceEntries, type BalanceEntry } from "./entries";

export const metadata: Metadata = { title: "Merchant account" };

function BalanceSheet({ balances }: { balances: Balances }) {
  const rows: Array<[label: string, meaning: string, amount: ReactNode]> = [
    ["Pending", "Captured, less fee and GST, and not settled yet.", <Money key="p" paise={balances.pending} />],
    ["Available", "Settled to the merchant.", <Money key="a" paise={balances.available} />],
    ["Reserved", "Held for payouts that have not finished.", <Money key="r" paise={-balances.reserved} />],
    [
      "Receivable",
      "Owed by the merchant after a refund its balance could not cover. The next settlement repays it first.",
      <Money key="o" paise={-balances.receivable} />,
    ],
    [
      "Payout eligible",
      "Available, less what is reserved or owed. Never below zero.",
      <span key="e" className="table-total"><Money paise={balances.payoutEligible} /></span>,
    ],
  ];
  return (
    <div className="table-scroll table-narrow" tabIndex={0} aria-label="Balance of this account">
      <table className="operations-table">
        <thead>
          <tr>
            <th scope="col">Balance</th>
            <th scope="col">What it is</th>
            <th scope="col" className="numeric">Amount</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, meaning, amount]) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td>{meaning}</td>
              <td className="numeric">{amount}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default async function MerchantAccountPage({
  params,
  searchParams,
}: {
  params: Promise<{ merchantAccountId: string }>;
  searchParams: Promise<{ environment?: QueryValue; entries?: string }>;
}) {
  const [{ merchantAccountId }, query] = await Promise.all([params, searchParams]);
  const path = `/balances/${encodeURIComponent(merchantAccountId)}`;
  const session = await requireSession(path, query.environment);
  const environmentId = await locateEnvironment(
    query.environment,
    path,
    (id) => `/api/admin/v1/environments/${id}/merchant-accounts/${encodeURIComponent(merchantAccountId)}/balances`,
  );
  const login = consoleLoginPath(path, environmentId);
  const base = `/api/admin/v1/environments/${environmentId}`;
  const accountPath = `${base}/merchant-accounts/${encodeURIComponent(merchantAccountId)}`;
  const [accounts, balances, fees, entries] = await Promise.all([
    readMerchantAccounts(environmentId, login),
    readBalances(environmentId, merchantAccountId, login),
    readList<ListPage<FeeVersion>>(
      `${base}/operations/fee-schedules?limit=25&merchantAccountId=${encodeURIComponent(merchantAccountId)}`,
      login,
    ),
    readList<BalanceEntry[]>(`${accountPath}/balance-transactions`, login),
  ]);
  const account = accounts?.find((item) => item.id === merchantAccountId);
  const canAdminister = permissionsFor(session.organisationRole).administer;
  const records = `environment=${environmentId}&merchantAccountId=${merchantAccountId}`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/balances", environmentId)}>← Balances</Link>
            <h1>{account?.name ?? merchantAccountId}</h1>
            <p>
              {account?.isDefault ? "The default account. " : ""}
              See its <Link href={`/payments?${records}`}>payments</Link>,{" "}
              <Link href={`/operations?${records}&resource=settlements`}>settlements</Link> and{" "}
              <Link href={`/operations?${records}&resource=payouts`}>payouts</Link>.
            </p>
          </div>
          <dl className="review-facts">
            <div><dt>Account</dt><dd>{merchantAccountId}</dd></div>
            {account ? <div><dt>Reference</dt><dd>{account.reference}</dd></div> : null}
          </dl>
        </header>

        <section className="resource-panel" aria-labelledby="balance-title">
          <div className="resource-heading">
            <div>
              <h2 id="balance-title">Balance</h2>
            </div>
          </div>
          {balances === null ? (
            <div className="callout callout-danger" role="alert">The balance is temporarily unavailable.</div>
          ) : (
            <>
              <BalanceSheet balances={balances} />
              {canAdminister ? (
                <SettleBalance
                  accountPath={accountPath}
                  csrfToken={session.csrfToken}
                  pending={balances.pending}
                  receivable={balances.receivable}
                />
              ) : (
                <p className="supporting-copy">Settling the pending balance {needsRole.administer}</p>
              )}
            </>
          )}
        </section>

        <section className="resource-panel" aria-labelledby="fees-title">
          <div className="resource-heading">
            <div>
              <h2 id="fees-title">Platform fee</h2>
              <p className="resource-note">Each capture pays the newest version that has started</p>
            </div>
          </div>
          {fees === null ? (
            <div className="callout callout-danger" role="alert">Fee versions are temporarily unavailable.</div>
          ) : null}
          {fees?.data.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No fee version</h3>
              <p>Captures are credited in full, without a fee or GST.</p>
            </div>
          ) : null}
          {fees?.data.length ? (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable fee versions table">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Version</th>
                    <th scope="col">Status</th>
                    <th scope="col">Applies from</th>
                    <th scope="col">Fee</th>
                    <th scope="col">Fee limits</th>
                    <th scope="col">GST on fee</th>
                  </tr>
                </thead>
                <tbody>
                  {fees.data.map((version) => (
                    <tr key={version.id}>
                      <th scope="row">{version.version}</th>
                      <td><StateBadge state={version.status} /></td>
                      <td><Timestamp value={version.effectiveFrom} /></td>
                      <td><FeeRate terms={version} /></td>
                      <td><FeeLimits terms={version} /></td>
                      <td>{formatPercent(version.gstBps)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {fees?.nextCursor ? (
            <p className="supporting-copy">
              <Link href={`/operations?${records}&resource=fee-schedules`}>Show every version</Link>
            </p>
          ) : null}
          {fees && canAdminister ? (
            <details className="fee-editor">
              <summary>Add a fee version</summary>
              <FeeVersionForm
                accountPath={accountPath}
                csrfToken={session.csrfToken}
                current={fees.data.find((version) => version.status === "IN_EFFECT")}
              />
            </details>
          ) : null}
        </section>

        <BalanceEntries
          entries={entries}
          environmentId={environmentId}
          showAll={query.entries === "all"}
          allHref={`${withEnvironment(path, environmentId)}&entries=all`}
        />
      </main>
    </ConsoleShell>
  );
}
