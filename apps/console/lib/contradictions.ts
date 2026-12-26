import type { Contradiction } from "@/lib/types";

/** What evidence said after RelayPay had already finished the record it names. */
export function contradiction({ action, details }: Contradiction): { label: string; meaning: string } {
  const recordedFailed = details.recordedStatus === "FAILED";
  switch (action) {
    case "PROVIDER_EVIDENCE_CONTRADICTS_RESULT":
      return {
        label: recordedFailed ? "The provider did it after all" : "The provider says it did not happen",
        meaning: recordedFailed
          ? "RelayPay recorded this operation as failed. The provider has since signed that it succeeded."
          : "RelayPay recorded this operation as succeeded. The provider has since signed that it did not happen.",
      };
    case "BANK_EVIDENCE_CONTRADICTS_RESULT":
      return {
        label: recordedFailed ? "The bank paid it after all" : "The bank says it was not paid",
        meaning: recordedFailed
          ? "RelayPay recorded this payout as failed. The bank has since signed that it paid, so it can no longer be retried."
          : "RelayPay recorded this payout as paid. The bank has since signed that it was not.",
      };
    case "RECOVERY_ANSWER_CONTRADICTS_RESULT":
      return {
        label: "A recovery action took effect after all",
        meaning: "RelayPay had settled this charge or message as never sent.",
      };
    case "INVOICE_PAID_TWICE":
      return {
        label: "The invoice was paid twice",
        meaning: "Two attempts succeeded. Refund one of them at the recurring-payment provider; RelayPay cannot.",
      };
    default:
      return { label: action, meaning: "" };
  }
}

/** The page that holds the evidence, when the console has one. */
export function evidencePath({ details }: Contradiction): string | null {
  if (details.paymentIntentId) return `/payments/${details.paymentIntentId}`;
  if (details.caseId) return `/recovery/${details.caseId}`;
  return null;
}
