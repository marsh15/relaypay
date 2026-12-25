import type { ReactNode } from "react";
import type { Session } from "@/lib/types";
import { LogoutButton } from "./logout-button";
import { PrimaryNav } from "./primary-nav";
import { RecordJump } from "./record-jump";
import { ScopedLink } from "./scoped-link";

export function ConsoleShell({ session, children }: { session: Session; children: ReactNode }) {
  return (
    <div className="console-shell">
      <header className="binding">
        <div className="binding-head">
          <ScopedLink className="compact-wordmark" href="/lab" aria-label="RelayPay Scenario Lab">
            <svg className="wordmark-mark" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 5.5h16M4 18.5h16" />
              <path d="M4 9h9.5a3.5 3.5 0 0 1 0 7H4" />
            </svg>
            RelayPay
          </ScopedLink>
        </div>
        <PrimaryNav>
          <RecordJump />
          <div className="binding-foot">
            <p className="sandbox-note">Synthetic sandbox · INR test values</p>
            <p className="organisation-badge" title={session.organisationId}>
              <strong>{session.organisationName ?? session.organisationId}</strong>
              <span>{session.displayName}</span>
            </p>
            <div className="binding-account">
              <span>{session.organisationRole?.replaceAll("_", " ").toLowerCase() ?? "no role"}</span>
              <LogoutButton csrfToken={session.csrfToken} />
            </div>
          </div>
        </PrimaryNav>
      </header>
      <div className="console-body">{children}</div>
    </div>
  );
}
