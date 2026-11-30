import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { safeConsoleDestination } from "@/lib/console-redirect";
import { getSession } from "@/lib/server-api";
import { LoginForm } from "./login-form";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string | string[] }>;
}) {
  const destination = safeConsoleDestination((await searchParams).next);
  if (await getSession()) redirect(destination);
  return (
    <main id="main-content" className="login-shell">
      <section className="login-intro" aria-labelledby="product-name">
        <h1 id="product-name" className="wordmark">
          <svg className="wordmark-mark" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 5.5h16M4 18.5h16" />
            <path d="M4 9h9.5a3.5 3.5 0 0 1 0 7H4" />
          </svg>
          RelayPay
        </h1>
        <p className="claim">
          Trace exactly what committed when a provider response disappears between effect and
          acknowledgement.
        </p>
        <div className="synthetic-notice" role="note">
          <strong>Synthetic data only.</strong> This sandbox never accepts real payment credentials
          or personal financial information.
        </div>
      </section>
      <section className="login-panel" aria-labelledby="login-title">
        <div>
          <h2 id="login-title">Sign in to inspect a demo tenant</h2>
          <p className="supporting-copy">
            Use one of the seeded administrator identities from the project quickstart.
          </p>
        </div>
        <LoginForm destination={destination} />
        <p className="login-footnote">
          Sessions are opaque, server-side, and isolated by organisation.
        </p>
      </section>
    </main>
  );
}
