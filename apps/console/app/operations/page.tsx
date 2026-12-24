import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { readList, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Operations workspace" };

type OperationsPage = { data: Array<Record<string, unknown>>; nextCursor: string | null };

const resources = [
  ["merchant-accounts", "Merchant accounts"],
  ["settlements", "Settlements"],
  ["beneficiaries", "Beneficiaries"],
  ["payouts", "Payouts"],
  ["connectors", "Connectors"],
  ["inbound-webhooks", "Inbound webhooks"],
  ["outbound-webhooks", "Outbound webhooks"],
  ["dead-letters", "Dead letters"],
  ["reconciliation", "Reconciliation"],
  ["api-keys", "API keys"],
  ["audit-logs", "Audit logs"],
  ["operational-metrics", "Operational metrics"],
] as const;

function columnLabel(key: string): string {
  const words = key.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replaceAll("_", " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const moneyColumns = new Set(["amount", "settledAmount"]);
// Only fixed vocabularies are reworded. References, codes, routes and actions show as recorded.
const vocabularyColumns = new Set(["kind", "type", "circuitState", "actorType", "targetType"]);

const publicId = /^[a-z]{2,5}_[0-9a-f]{16,}$/;

function Cell({ column, value }: { column: string; value: unknown }) {
  if (typeof value === "string" && publicId.test(value)) return <code>{value}</code>;
  if (typeof value === "string" && /(^|[a-z])status$/i.test(column)) return <StateBadge state={value} />;
  if (typeof value === "number" && moneyColumns.has(column)) return <Money paise={value} />;
  if (typeof value === "string" && /[a-z]At$/.test(column)) return <Timestamp value={value} />;
  if (typeof value === "string" && vocabularyColumns.has(column)) return <>{value.replaceAll("_", " ")}</>;
  return <>{displayValue(value)}</>;
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "object") return "Structured data";
  return String(value);
}

export default async function OperationsWorkspace({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; resource?: string; after?: string }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/operations", query.environment);
  const login = consoleLoginPath("/operations", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  // "usage" was a second name for the same request log; keep its old links working.
  const requested = query.resource === "usage" ? "operational-metrics" : query.resource;
  const resource = resources.find(([key]) => key === requested)?.[0] ?? resources[0][0];

  let page: OperationsPage = { data: [], nextCursor: null };
  let error: string | null = null;
  if (environment) {
    const params = new URLSearchParams({ limit: "25" });
    if (query.after) params.set("after", query.after);
    const records = await readList<OperationsPage>(
      `/api/admin/v1/environments/${environment.id}/operations/${resource}?${params}`,
      login,
    );
    if (records) page = records;
    else error = "This operational view is temporarily unavailable.";
  }

  const columns = Array.from(
    new Set(page.data.flatMap((item) => Object.keys(item).filter((key) => key !== "details"))),
  ).slice(0, 6);

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Operations workspace</h1>
            <p>Inspect synthetic payment state without exposing credentials or raw request bytes.</p>
          </div>
          <form className="environment-picker" method="get">
            <input type="hidden" name="resource" value={resource} />
            <label htmlFor="environment">Environment</label>
            <select id="environment" name="environment" defaultValue={environment?.id}>
              {environments.map((item) => (
                <option value={item.id} key={item.id}>
                  {item.name} · {item.type.replaceAll("_", " ")}
                </option>
              ))}
            </select>
            <button className="button button-secondary" type="submit">Apply scope</button>
          </form>
        </header>

        <div className="operations-layout">
          <nav className="resource-nav" aria-label="Operational resources">
            {resources.map(([key, label]) => (
              <Link
                key={key}
                href={`/operations?environment=${environment?.id ?? ""}&resource=${key}`}
                aria-current={resource === key ? "page" : undefined}
              >
                {label}
              </Link>
            ))}
          </nav>

          <section className="resource-panel" aria-labelledby="resource-title">
            <div className="resource-heading">
              <div>
                <h2 id="resource-title">
                  {resources.find(([key]) => key === resource)?.[1]}
                </h2>
              </div>
              <span className="record-count">{page.data.length} records on this page</span>
            </div>
            {error ? <div className="callout callout-danger" role="alert">{error}</div> : null}
            {!environment ? (
              <div className="resource-empty" role="status">
                <h3>No active environments</h3>
                <p>Create an organisation environment before opening operational views.</p>
              </div>
            ) : null}
            {environment && !error && page.data.length === 0 ? (
              <div className="resource-empty" role="status">
                <h3>No {resources.find(([key]) => key === resource)?.[1].toLowerCase()}</h3>
                <p>This scoped synthetic environment has no matching records yet.</p>
              </div>
            ) : null}
            {page.data.length > 0 ? (
              <div className="table-scroll" tabIndex={0} aria-label="Scrollable operational records">
                <table className="operations-table">
                  <thead><tr>{columns.map((column) => <th scope="col" key={column} className={moneyColumns.has(column) ? "numeric" : undefined}>{columnLabel(column)}</th>)}<th scope="col">Evidence</th></tr></thead>
                  <tbody>
                    {page.data.map((item, index) => (
                      <tr key={String(item.id ?? index)}>
                        {columns.map((column) => <td key={column} className={moneyColumns.has(column) ? "numeric" : undefined}><Cell column={column} value={item[column]} /></td>)}
                        <td><SafeJson value={item} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
            <div className="pagination-actions">
              {query.after ? (
                <Link className="button button-secondary" href={`/operations?environment=${environment?.id}&resource=${resource}`}>First page</Link>
              ) : <span />}
              {page.nextCursor ? (
                <Link className="button button-primary" href={`/operations?environment=${environment?.id}&resource=${resource}&after=${encodeURIComponent(page.nextCursor)}`}>Next page</Link>
              ) : null}
            </div>
          </section>
        </div>
      </main>
    </ConsoleShell>
  );
}
