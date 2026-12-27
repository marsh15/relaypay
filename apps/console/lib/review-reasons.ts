/** What RelayPay asked the provider for, by the kind of the operation. */
export const requestNames: Record<string, string> = {
  AUTHORIZE: "Authorization",
  CAPTURE: "Capture",
  REFUND: "Refund",
  VOID: "Void",
};

export type ReviewReason = { label: string; meaning: string };

// The codes and their causes are described in docs/operations/runbook.md.
const reasons = new Map<string, ReviewReason>([
  // Provider operations
  ["PROVIDER_INDETERMINATE", {
    label: "No final answer",
    meaning: "Five lookups brought no final answer. RelayPay keeps asking, at most 15 minutes apart, and settles the operation on the first one.",
  }],
  ["PENDING_DEADLINE_EXCEEDED", {
    label: "Customer did not answer",
    meaning: "The provider waited for the customer to approve the payment until the time ran out. RelayPay keeps asking, because the customer may still answer. A void is refused, because nothing was authorized.",
  }],
  ["APPLY_FAILURE", {
    label: "Answer not recorded",
    meaning: "The provider gave a verified answer, but RelayPay failed three times to record it.",
  }],
  ["INVALID_EVIDENCE", {
    label: "Answer failed verification",
    meaning: "The provider's answer had a wrong signature, format or operation, so RelayPay did not use it.",
  }],
  ["MISMATCHED_EVIDENCE", {
    label: "Answer names another operation",
    meaning: "The provider's signed answer was about a different operation, so RelayPay did not use it.",
  }],
  // Payouts
  ["BANK_OUTCOME_PENDING", {
    label: "Bank still processing",
    meaning: "The bank has the payout and has not finished it.",
  }],
  ["BANK_TRANSPORT_AMBIGUOUS", {
    label: "No usable answer",
    meaning: "The bank gave no answer, or an error, so it may or may not have the payout.",
  }],
  ["BANK_EFFECT_NOT_FOUND", {
    label: "Not known to the bank yet",
    meaning: "The bank does not list this payout. RelayPay waits before it takes that as final.",
  }],
  ["BANK_SIGNATURE_INVALID", {
    label: "Answer failed verification",
    meaning: "The bank's answer had no valid signature, so RelayPay did not use it.",
  }],
  ["BANK_RESPONSE_INVALID", {
    label: "Unreadable answer",
    meaning: "The bank's answer was signed but could not be read.",
  }],
  ["BANK_RESPONSE_MISMATCHED", {
    label: "Answer names another payout",
    meaning: "The bank's signed answer did not match this payout, so RelayPay did not use it.",
  }],
]);

/** Whether RelayPay asks again by itself. After any other reason a person has to. */
export function keepsAsking(code: string | null | undefined): boolean {
  return code === "PROVIDER_INDETERMINATE" || code === "PENDING_DEADLINE_EXCEEDED";
}

/** A code without an entry is shown as recorded rather than explained wrongly. */
export function reviewReason(code: string | null | undefined): ReviewReason {
  if (!code) return { label: "No reason recorded", meaning: "" };
  return reasons.get(code) ?? { label: code, meaning: "" };
}
