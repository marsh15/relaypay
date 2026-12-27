"use client";

import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import { ScopedLink } from "./scoped-link";

const groups = [
  { label: "Proof", links: [["/lab", "Scenario Lab"]] },
  {
    label: "Records",
    links: [
      ["/payments", "Payments"],
      ["/ledger", "Ledger"],
      ["/operations", "Operations"],
    ],
  },
  {
    label: "Money movement",
    links: [
      ["/balances", "Balances"],
      ["/settlement", "Settlement"],
      ["/reconcile", "Reconcile"],
      ["/mismatches", "Mismatches"],
    ],
  },
  {
    label: "Casework",
    links: [
      ["/review", "Review queue"],
      ["/recovery", "Recovery"],
      ["/disputes", "Disputes"],
      ["/risk", "Risk"],
    ],
  },
  { label: "Automation", links: [["/agents", "Agents"]] },
] as const;

export function PrimaryNav({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  // The menu belongs to the page it was opened on, so navigating closes it.
  const [openOn, setOpenOn] = useState<string | null>(null);
  const open = openOn === pathname;

  return (
    <>
      <button
        className="binding-toggle"
        type="button"
        aria-expanded={open}
        aria-controls="binding-panel"
        onClick={() => setOpenOn(open ? null : pathname)}
      >
        <svg viewBox="0 0 20 20" aria-hidden="true">
          {open ? <path d="M5 5l10 10M15 5L5 15" /> : <path d="M3 6h14M3 10h14M3 14h14" />}
        </svg>
        Menu
      </button>
      <div id="binding-panel" className="binding-panel" data-open={open}>
        <nav aria-label="Primary navigation">
          {groups.map((group) => (
            <div className="nav-group" key={group.label}>
              <p className="nav-group-label" aria-hidden="true">
                {group.label}
              </p>
              <ul>
                {group.links.map(([href, label]) => {
                  const current = pathname === href || pathname.startsWith(`${href}/`);
                  return (
                    <li key={href}>
                      <ScopedLink
                        className="nav-link"
                        href={href}
                        aria-current={current ? "page" : undefined}
                      >
                        {label}
                      </ScopedLink>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>
        {children}
      </div>
    </>
  );
}
