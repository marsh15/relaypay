import { Suspense } from "react";
import { ScopedLink } from "@/components/scoped-link";

export default function NotFound() {
  return (
    <main id="main-content" className="centered-state">
      <h1>Resource not found</h1>
      <p>The record does not exist or is not available to this organisation.</p>
      <Suspense>
        <ScopedLink className="button button-primary" href="/lab">
          Return to Scenario Lab
        </ScopedLink>
      </Suspense>
    </main>
  );
}
