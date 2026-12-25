import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { Digest, listLimit, Money, RecordCount, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { accountName, readMerchantAccounts } from "@/lib/merchant-accounts";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import { SettlementAsk } from "./ask";

export const metadata: Metadata = { title: "Settlement intelligence" };

type Policy = {
  id: string;
  merchantAccountId: string | null;
  version: number;
  timezone: string;
  cutoff: string;
  settlementDelayDays: number;
  weekendHandling: string;
  status: string;
};
type Forecast = {
  id: string;
  merchantAccountId: string | null;
  businessDate: string;
  sequence: number;
  expectedSettlementAmount: number;
  expectedArrivalDate: string;
  createdAt: string;
  snapshotSha256: string;
};
type Question = {
  id: string;
  merchantAccountId: string | null;
  question: string;
  intent: string;
  status: string;
  askedAt: string;
};

/** The API returns at most this many policies, newest first. */
const policyLimit = 100;

/** The rules a forecast or question about this account would use. */
function policyText(policies: Policy[] | null, accountId: string): string {
  if (policies === null) return "Its settlement policy could not be read.";
  const policy = policies.find((item) => item.merchantAccountId === accountId && item.status === "ACTIVE");
  if (policy) {
    const weekends = policy.weekendHandling === "SKIP" ? "skipped" : "included";
    return `Policy ${policy.version}: ${policy.timezone} · cutoff ${policy.cutoff} · T+${policy.settlementDelayDays} · weekends ${weekends}`;
  }
  return policies.length >= policyLimit
    ? `Its policy is not among the latest ${policyLimit}.`
    : "No policy yet. The default one is created with its first forecast or question.";
}

export default async function SettlementPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/settlement", query.environment);
  const login = consoleLoginPath("/settlement", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const base = environment
    ? `/api/admin/v1/environments/${environment.id}`
    : null;
  const [accounts, policies, forecasts, questions] = await Promise.all([
    environment ? readMerchantAccounts(environment.id, login) : [],
    base ? readList<Policy[]>(`${base}/settlement-policies?limit=${policyLimit}`, login) : [],
    base ? readList<Forecast[]>(`${base}/settlement-forecasts?limit=${listLimit}`, login) : [],
    base ? readList<Question[]>(`${base}/settlement-questions?limit=${listLimit}`, login) : [],
  ]);

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Settlement intelligence</h1>
            <p>
              Ask one of four supported questions; every number comes from fixed
              tenant-scoped queries with immutable citations.
            </p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        {environment ? (
          <SettlementAsk
            environmentId={environment.id}
            csrfToken={session.csrfToken}
            accounts={(accounts ?? []).map((account) => ({
              id: account.id,
              label: account.isDefault ? `${account.name} (default)` : account.name,
              policy: policyText(policies, account.id),
            }))}
          />
        ) : null}
        <section className="resource-panel" aria-labelledby="settlement-forecast-title">
          <div className="resource-heading">
            <div>
              <h2 id="settlement-forecast-title">Forecasts</h2>
              <p className="resource-note">Newest first, taken before cutoff; a re-forecast adds a sequence</p>
            </div>
            {forecasts ? <RecordCount count={forecasts.length} noun="forecasts" /> : null}
          </div>
          {forecasts === null ? (
            <div className="callout callout-danger" role="alert">Forecasts are temporarily unavailable.</div>
          ) : forecasts.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No forecasts yet</h3>
              <p>The worker records one immutable forecast per merchant account and business date.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable forecasts">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Business date</th>
                    <th scope="col">Merchant account</th>
                    <th scope="col">Arrival</th>
                    <th scope="col">Taken</th>
                    <th scope="col">Snapshot digest</th>
                    <th scope="col" className="numeric">Expected</th>
                  </tr>
                </thead>
                <tbody>
                  {forecasts.map((item) => (
                    <tr key={item.id}>
                      <th scope="row">
                        <time dateTime={item.businessDate}>{item.businessDate}</time> · sequence {item.sequence}
                        <div><code>{item.id}</code></div>
                      </th>
                      <td>{accountName(accounts, item.merchantAccountId)}</td>
                      <td><time dateTime={item.expectedArrivalDate}>{item.expectedArrivalDate}</time></td>
                      <td><Timestamp value={item.createdAt} /></td>
                      <td><Digest value={item.snapshotSha256} /></td>
                      <td className="numeric"><Money paise={item.expectedSettlementAmount} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
        <section className="resource-panel" aria-labelledby="settlement-questions-title">
          <div className="resource-heading">
            <div>
              <h2 id="settlement-questions-title">Questions</h2>
            </div>
            {questions ? <RecordCount count={questions.length} noun="questions" /> : null}
          </div>
          {questions === null ? (
            <div className="callout callout-danger" role="alert">Questions are temporarily unavailable.</div>
          ) : questions.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No questions yet</h3>
              <p>Ask one of the four supported questions above.</p>
            </div>
          ) : (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable questions">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Question</th>
                    <th scope="col">Merchant account</th>
                    <th scope="col">Intent</th>
                    <th scope="col">State</th>
                    <th scope="col">Asked</th>
                  </tr>
                </thead>
                <tbody>
                  {questions.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <Link
                          href={`/settlement/${item.id}?environment=${environment?.id}`}
                        >
                          {item.question.length > 64
                            ? `${item.question.slice(0, 64)}…`
                            : item.question}
                        </Link>
                      </td>
                      <td>{accountName(accounts, item.merchantAccountId)}</td>
                      <td>{item.intent.replaceAll("_", " ")}</td>
                      <td><StateBadge state={item.status} /></td>
                      <td><Timestamp value={item.askedAt} /></td>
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
