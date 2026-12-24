import type { Metadata } from "next";
import { ConsoleShell } from "@/components/console-shell";
import type { QueryValue } from "@/lib/console-redirect";
import { permissionsFor } from "@/lib/permissions";
import { requireSession } from "@/lib/server-reads";
import { ScenarioLab } from "./scenario-lab";

export const metadata: Metadata = { title: "Scenario Lab" };

export default async function LabPage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const session = await requireSession("/lab", (await searchParams).environment);
  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-lab">
        <header className="page-header">
          <div>
            <h1>Scenario Lab</h1>
          </div>
          <p>
            Run a deterministic provider fault, then inspect the immutable operation, ledger,
            event, and delivery evidence produced by recovery.
          </p>
        </header>
        <ScenarioLab
          csrfToken={session.csrfToken}
          permitted={permissionsFor(session.organisationRole).administer}
        />
      </main>
    </ConsoleShell>
  );
}
