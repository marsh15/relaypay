import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { ReviewNotice } from "@/components/review-notice";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { accountName, readMerchantAccounts } from "@/lib/merchant-accounts";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";
import type { ListPage } from "@/lib/types";
import { resources, type ResourceKey } from "./resources";

export const metadata: Metadata = { title: "Operations workspace" };

const keys = Object.keys(resources) as ResourceKey[];

export default async function OperationsWorkspace({
  searchParams,
}: {
  searchParams: Promise<{
    environment?: QueryValue;
    resource?: string;
    status?: string;
    merchantAccountId?: string;
    after?: string;
  }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/operations", query.environment);
  const login = consoleLoginPath("/operations", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  // "usage" was a second name for the same request log; keep its old links working.
  const requested = query.resource === "usage" ? "operational-metrics" : query.resource;
  const key = keys.find((item) => item === requested) ?? keys[0];
  const { label, Records, statuses = [], byAccount = false } = resources[key];
  const status = statuses.find((item) => item === query.status);
  const account = byAccount ? query.merchantAccountId : undefined;

  // What this view shows, without its page; a filter the API route does not take is dropped.
  const view = new URLSearchParams({ environment: environment?.id ?? "", resource: key });
  const filters = new URLSearchParams();
  if (status) filters.set("status", status);
  if (account) filters.set("merchantAccountId", account);
  for (const [name, value] of filters) view.set(name, value);

  const [page, accounts] = environment
    ? await Promise.all([
        readList<ListPage<unknown>>(
          `/api/admin/v1/environments/${environment.id}/operations/${key}?${new URLSearchParams([
            ...filters, ["limit", "25"], ...(query.after ? [["after", query.after]] : []),
          ])}`,
          login,
        ),
        byAccount ? readMerchantAccounts(environment.id, login) : null,
      ])
    : [{ data: [], nextCursor: null }, null];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Operations workspace</h1>
            <p>Inspect synthetic payment state without exposing credentials or raw request bytes.</p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment}>
            <input type="hidden" name="resource" value={key} />
          </EnvironmentPicker>
        </header>

        {environment ? <ReviewNotice environmentId={environment.id} loginPath={login} /> : null}
        <div className="operations-layout">
          <nav className="resource-nav" aria-label="Operational resources">
            {keys.map((item) => (
              <Link
                key={item}
                href={`/operations?environment=${environment?.id ?? ""}&resource=${item}`}
                aria-current={key === item ? "page" : undefined}
              >
                {resources[item].label}
              </Link>
            ))}
          </nav>

          <section className="resource-panel" aria-labelledby="resource-title">
            <div className="resource-heading">
              <div>
                <h2 id="resource-title">{label}</h2>
                <p className="resource-note">Newest first</p>
              </div>
              {statuses.length || byAccount ? (
                <form className="environment-picker" method="get" aria-label={`Filter ${label.toLowerCase()}`}>
                  <input type="hidden" name="environment" value={environment?.id ?? ""} />
                  <input type="hidden" name="resource" value={key} />
                  {statuses.length ? (
                    <>
                      <label htmlFor="status">Status</label>
                      <select id="status" name="status" defaultValue={status ?? ""}>
                        <option value="">All statuses</option>
                        {statuses.map((item) => (
                          <option value={item} key={item}>{item.replaceAll("_", " ").toLowerCase()}</option>
                        ))}
                      </select>
                    </>
                  ) : null}
                  {accounts ? (
                    <>
                      <label htmlFor="merchant-account">Merchant account</label>
                      <select id="merchant-account" name="merchantAccountId" defaultValue={account ?? ""}>
                        <option value="">All accounts</option>
                        {accounts.map((item) => (
                          <option value={item.id} key={item.id}>{item.name}</option>
                        ))}
                      </select>
                    </>
                  ) : null}
                  <button className="button button-secondary" type="submit">Apply filter</button>
                </form>
              ) : null}
              {page ? (
                <span className="record-count">
                  {page.data.length} {page.data.length === 1 ? "record" : "records"} on this page
                </span>
              ) : null}
            </div>
            {page === null ? (
              <div className="callout callout-danger" role="alert">
                This operational view is temporarily unavailable.
              </div>
            ) : !environment ? (
              <div className="resource-empty" role="status">
                <h3>No active environments</h3>
                <p>Create an organisation environment before opening operational views.</p>
              </div>
            ) : page.data.length === 0 ? (
              <div className="resource-empty" role="status">
                <h3>No {label.replace(/^\w(?=[a-z])/, (first) => first.toLowerCase())}</h3>
                <p>
                  {status || account
                    ? "None match this filter. "
                    : "This environment has none yet."}
                  {status || account ? (
                    <Link href={`/operations?environment=${environment.id}&resource=${key}`}>Show all</Link>
                  ) : null}
                </p>
              </div>
            ) : (
              <Records
                rows={page.data}
                scope={{
                  href: (path) => withEnvironment(path, environment.id),
                  accountName: (id) => accountName(accounts, id),
                }}
              />
            )}
            <div className="pagination-actions">
              {query.after ? (
                <Link className="button button-secondary" href={`/operations?${view}`}>First page</Link>
              ) : <span />}
              {page?.nextCursor ? (
                <Link
                  className="button button-primary"
                  href={`/operations?${view}&after=${encodeURIComponent(page.nextCursor)}`}
                >
                  Next page
                </Link>
              ) : null}
            </div>
          </section>
        </div>
      </main>
    </ConsoleShell>
  );
}
