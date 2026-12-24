export type Permissions = {
  /** Drafts, packages, submissions, recovery actions, risk reviews and annotations. */
  operate: boolean;
  /** Approval decisions and risk dispositions. */
  decide: boolean;
  /** Scenario runs, webhook replays and provider lookups. */
  administer: boolean;
};

/**
 * What the API will accept from this role (packages/relaypay/identity/security.py). The API
 * still decides; this only keeps the console from offering commands that would be refused.
 */
export function permissionsFor(role: string | null | undefined): Permissions {
  const administer = role === "ORGANISATION_ADMIN";
  return {
    operate: administer || role === "OPERATIONS_ANALYST",
    decide: administer || role === "APPROVER",
    administer,
  };
}

export const needsRole = {
  operate: "needs an operations analyst or organisation administrator.",
  decide: "needs an approver or organisation administrator.",
  administer: "needs an organisation administrator.",
} as const satisfies Record<keyof Permissions, string>;
