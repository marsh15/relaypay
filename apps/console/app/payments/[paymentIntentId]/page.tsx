import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { ConsoleShell } from "@/components/console-shell";
import { DeliverySection } from "@/components/evidence/delivery-section";
import { IdempotencySection } from "@/components/evidence/idempotency-section";
import { LedgerSection } from "@/components/evidence/ledger-section";
import { LifecycleSection } from "@/components/evidence/lifecycle-section";
import { ProofSummary } from "@/components/evidence/proof-summary";
import { ProviderSection } from "@/components/evidence/provider-section";
import { SafeJson } from "@/components/evidence/safe-json";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import type { Evidence } from "@/lib/evidence-types";
import { permissionsFor } from "@/lib/permissions";
import { readRecord, requireSession, selectEnvironment } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Payment evidence" };

const sections = [
  ["lifecycle", "Lifecycle"],
  ["idempotency", "Idempotency"],
  ["provider", "Provider evidence"],
  ["ledger", "Ledger"],
  ["delivery", "Events and delivery"],
] as const;

export default async function PaymentEvidencePage({
  params,
  searchParams,
}: {
  params: Promise<{ paymentIntentId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ paymentIntentId }, query] = await Promise.all([params, searchParams]);
  const path = `/payments/${encodeURIComponent(paymentIntentId)}`;
  const session = await requireSession(path, query.environment);
  const login = consoleLoginPath(path, query.environment);
  const [{ environments }, evidence] = await Promise.all([
    selectEnvironment(query.environment, login),
    readRecord<Evidence>(
      `/api/v1/payment_intents/${encodeURIComponent(paymentIntentId)}/evidence`,
      login,
    ),
  ]);
  // Evidence is readable across the organisation's environments, so the page takes its scope from
  // the payment. Otherwise a TEST payment would open under a LIVE_LIKE console.
  const environmentId = evidence.paymentIntent.environmentId;
  if (query.environment !== environmentId) redirect(withEnvironment(path, environmentId));
  const environment = environments.find((item) => item.id === environmentId);
  const { administer, operate } = permissionsFor(session.organisationRole);
  const { customer, refundAvailability } = evidence.paymentIntent;
  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-evidence">
        <header className="evidence-page-header">
          <div>
            <Link className="back-link" href={withEnvironment("/payments", environmentId)}>
              ← Payments
            </Link>
            <h1>Payment evidence</h1>
          </div>
          <dl>
            <div>
              <dt>Payment intent</dt>
              <dd>{evidence.paymentIntent.id}</dd>
            </div>
            <div>
              <dt>Environment</dt>
              <dd>{environment ? `${environment.name} · ${environment.type.replaceAll("_", " ")}` : environmentId}</dd>
            </div>
            <div>
              <dt>Merchant reference</dt>
              <dd>{evidence.paymentIntent.merchantReference}</dd>
            </div>
            <div>
              <dt>Customer</dt>
              <dd>{customer.displayName ?? customer.merchantCustomerReference}</dd>
            </div>
          </dl>
        </header>
        <ProofSummary evidence={evidence} />
        <details className="mobile-contents">
          <summary>Evidence sections</summary>
          <EvidenceLinks />
        </details>
        <div className="evidence-layout">
          <aside className="contents-rail" aria-label="Evidence sections">
            <p>On this page</p>
            <EvidenceLinks />
          </aside>
          <div className="evidence-column">
            <LifecycleSection evidence={evidence} />
            <IdempotencySection evidence={evidence} />
            <ProviderSection evidence={evidence} csrfToken={session.csrfToken} canOperate={operate} />
            <LedgerSection evidence={evidence} />
            <DeliverySection
              evidence={evidence}
              csrfToken={session.csrfToken}
              canAdminister={administer}
            />
            {operate && refundAvailability.captured > 0 ? (
              <p>
                Did the customer dispute this payment?{" "}
                <Link href={`/disputes?${new URLSearchParams({ environment: environmentId, payment: evidence.paymentIntent.id })}`}>
                  Record a dispute
                </Link>
              </p>
            ) : null}
            <SafeJson value={evidence} />
          </div>
        </div>
      </main>
    </ConsoleShell>
  );
}

function EvidenceLinks() {
  return (
    <ol>
      {sections.map(([id, label]) => (
        <li key={id}>
          <a href={`#${id}`}>{label}</a>
        </li>
      ))}
    </ol>
  );
}
