import type { Metadata } from "next";
import Link from "next/link";
import { AccountFilter } from "@/components/account-filter";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { Money, StateBadge, stateLabel, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readMerchantAccounts } from "@/lib/merchant-accounts";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import type { ListPage } from "@/lib/types";

export const metadata: Metadata = { title: "Payments" };

type Payment = {
  id: string;
  merchantReference: string;
  amount: number;
  capturedAmount: number | null;
  status: string;
  /** The kind of a request whose result is not known yet, which the status does not show. */
  unverified: string | null;
  createdAt: string;
};

const unverified: Record<string, string> = {
  AUTHORIZE: "Authorization", CAPTURE: "Capture", REFUND: "Refund", VOID: "Void",
};
const statuses = [
  "created",
  "requires_action",
  "authorised",
  "captured",
  "partially_refunded",
  "refunded",
  "failed",
  "expired",
  "cancelled",
] as const;

export default async function PaymentsWorkspace({
  searchParams,
}: {
  searchParams: Promise<{
    environment?: QueryValue;
    status?: string;
    merchantAccountId?: string;
    merchantReference?: string;
    after?: string;
  }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/payments", query.environment);
  const login = consoleLoginPath("/payments", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const status = statuses.find((item) => item === query.status);

  const filters = new URLSearchParams();
  if (status) filters.set("status", status);
  if (query.merchantAccountId) filters.set("merchantAccountId", query.merchantAccountId);
  const reference = query.merchantReference?.trim();
  if (reference) filters.set("merchantReference", reference);
  const filtered = filters.size > 0;

  const [page, accounts] = environment
    ? await Promise.all([
        readList<ListPage<Payment>>(
          `/api/admin/v1/environments/${environment.id}/operations/payments?${new URLSearchParams([
            ...filters, ["limit", "25"], ...(query.after ? [["after", query.after]] : []),
          ])}`,
          login,
        ),
        readMerchantAccounts(environment.id, login),
      ])
    : [{ data: [], nextCursor: null }, null];

  const scope = `environment=${environment?.id ?? ""}`;
  const view = `/payments?${scope}${filtered ? `&${filters}` : ""}`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Payments</h1>
            <p>Read-only list of synthetic payment intents. Open one for its full evidence trail.</p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>

        <section className="resource-panel" aria-labelledby="payments-title">
          <div className="resource-heading">
            <div>
              <h2 id="payments-title">Payment intents</h2>
            </div>
            <form className="environment-picker" method="get" aria-label="Filter payments">
              {environment ? <input type="hidden" name="environment" value={environment.id} /> : null}
              <span className="filter-field">
                <label htmlFor="merchantReference">Merchant reference</label>
                <input
                  id="merchantReference"
                  name="merchantReference"
                  type="text"
                  defaultValue={reference}
                  maxLength={128}
                  autoComplete="off"
                  spellCheck={false}
                />
              </span>
              <span className="filter-field">
                <label htmlFor="status">Status</label>
                <select id="status" name="status" defaultValue={status ?? ""}>
                  <option value="">All statuses</option>
                  {statuses.map((item) => (
                    <option value={item} key={item}>
                      {stateLabel(item)}
                    </option>
                  ))}
                </select>
              </span>
              <AccountFilter accounts={accounts} selected={query.merchantAccountId} />
              <button className="button button-secondary" type="submit">Apply filter</button>
            </form>
            {page ? (
              <span className="record-count">
                {page.data.length} {page.data.length === 1 ? "payment" : "payments"} on this page
              </span>
            ) : null}
          </div>
          {page === null ? (
            <div className="callout callout-danger" role="alert">Payments are temporarily unavailable.</div>
          ) : null}
          {!environment ? (
            <div className="resource-empty" role="status">
              <h3>No active environments</h3>
              <p>Create an organisation environment before opening payments.</p>
            </div>
          ) : null}
          {environment && page?.data.length === 0 ? (
            <div className="resource-empty" role="status">
              <h3>No payments</h3>
              <p>
                {filtered ? (
                  <>None match this filter. <Link href={`/payments?${scope}`}>Show all</Link></>
                ) : (
                  "This environment has none yet."
                )}
              </p>
            </div>
          ) : null}
          {page?.data.length ? (
            <div className="table-scroll" tabIndex={0} aria-label="Scrollable payments table">
              <table className="operations-table">
                <caption>Payment intents, newest first</caption>
                <thead>
                  <tr>
                    <th scope="col">Merchant reference</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="numeric">Ordered</th>
                    <th scope="col" className="numeric">Captured</th>
                    <th scope="col">Created</th>
                  </tr>
                </thead>
                <tbody>
                  {page.data.map((payment) => (
                    <tr key={payment.id}>
                      <td>
                        <Link href={`/payments/${encodeURIComponent(payment.id)}?${scope}`}>
                          {payment.merchantReference}
                        </Link>
                        <div>
                          <code>{payment.id}</code>
                        </div>
                      </td>
                      <td>
                        <StateBadge state={payment.status} />
                        {payment.unverified && payment.status !== "requires_action" ? (
                          <div>{unverified[payment.unverified] ?? payment.unverified} result not verified</div>
                        ) : null}
                      </td>
                      <td className="numeric">
                        <Money paise={payment.amount} />
                      </td>
                      <td className="numeric">
                        {payment.capturedAmount ? <Money paise={payment.capturedAmount} /> : "—"}
                      </td>
                      <td><Timestamp value={payment.createdAt} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          <div className="pagination-actions">
            {query.after ? (
              <Link className="button button-secondary" href={view}>
                First page
              </Link>
            ) : (
              <span />
            )}
            {page?.nextCursor ? (
              <Link
                className="button button-primary"
                href={`${view}&after=${encodeURIComponent(page.nextCursor)}`}
              >
                Next page
              </Link>
            ) : null}
          </div>
        </section>
      </main>
    </ConsoleShell>
  );
}
