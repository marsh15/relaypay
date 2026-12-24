import type { Metadata } from "next";
import { ConsoleShell } from "@/components/console-shell";
import type { QueryValue } from "@/lib/console-redirect";
import { requireSession } from "@/lib/server-reads";
import { ReconcileForm } from "./reconcile-form";

export const metadata: Metadata = { title: "Seller reconciliation" };

export default async function ReconcilePage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const session = await requireSession("/reconcile", (await searchParams).environment);

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Seller reconciliation</h1>
            <p>
              Compare a settlement CSV with a seller orders CSV to find missing or mismatched records.
            </p>
          </div>
        </header>
        <ReconcileForm csrfToken={session.csrfToken} />
      </main>
    </ConsoleShell>
  );
}
