import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { ConsoleShell } from "@/components/console-shell";
import { getSession } from "@/lib/server-api";
import { ReconcileForm } from "./reconcile-form";

export const metadata: Metadata = { title: "Seller reconciliation" };

export default async function ReconcilePage() {
  const session = await getSession();
  if (!session) redirect("/login?next=/reconcile");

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
