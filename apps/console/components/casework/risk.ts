/** The stored merchant sites that can be reviewed (packages/relaypay/risk_review/snapshot.py). */
export const merchantSites: Record<string, string> = {
  COMPLETE_CLEAN: "Complete site",
  MISSING_POLICIES: "Site without policies",
  YOUNG_DOMAIN: "Site on a new domain",
  PRICE_OUTLIER: "Site with one extreme price",
  SUSPICIOUS_CLAIMS: "Site with suspicious claims",
  PROHIBITED_CATEGORY: "Site in a prohibited category",
};

/** "GUARANTEED_RETURN" or "domain_age" as "Guaranteed return" and "Domain age". */
export function codeWords(code: string): string {
  const words = code.replaceAll("_", " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Which check found something. The claims are searched for with fixed rules, not by an outside model. */
export function checkWords(checkKey: string): string {
  return checkKey === "model_claims" ? "Search for risky claims" : codeWords(checkKey);
}

export function siteName(siteRef: string): string {
  return merchantSites[siteRef] ?? codeWords(siteRef);
}

/** Why a review needs a person (packages/relaypay/risk_review/checks.py). */
const escalations: Record<string, string> = {
  GUARANTEED_RETURN: "the site promises a guaranteed return",
  COUNTERFEIT: "the site seems to sell counterfeit goods",
  PROHIBITED_CATEGORY: "the merchant's category is not allowed",
  IMPERSONATION: "the merchant's name does not match the owner of the domain",
  HIGH_SEVERITY: "the total risk is high",
  CRITICAL_SEVERITY: "the total risk or one of the checks is critical",
};

export function escalationWords(reason: string): string {
  return escalations[reason] ?? codeWords(reason).toLowerCase();
}

/** What a person can decide about an escalated review. */
export const dispositions: Record<string, string> = {
  REJECT_ONBOARDING: "Reject the merchant",
  REQUEST_DOCUMENTS: "Ask the merchant for documents",
  CLOSE_NO_ACTION: "Close it, no action needed",
};
