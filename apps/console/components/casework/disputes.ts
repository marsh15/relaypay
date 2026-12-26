import { formatGap } from "@/lib/format-time";

type Reason = { label: string; claim: string; evidence: string[] };

/** What a customer can claim, and the evidence that answers it (packages/relaypay/disputes/evidence.py). */
export const disputeReasons: Record<string, Reason> = {
  FRAUD: {
    label: "Fraud",
    claim: "The customer says they did not make this payment.",
    evidence: ["authenticationResult", "customerCommunication"],
  },
  PRODUCT_NOT_RECEIVED: {
    label: "Product not received",
    claim: "The customer says nothing arrived.",
    evidence: ["deliveryStatus", "deliveryProof"],
  },
  NOT_AS_DESCRIBED: {
    label: "Not as described",
    claim: "The customer says the product is not what was sold.",
    evidence: ["invoice", "productDescription"],
  },
  DUPLICATE: {
    label: "Charged twice",
    claim: "The customer says they paid twice for one order.",
    evidence: ["relatedPaymentId"],
  },
  CREDIT_NOT_PROCESSED: {
    label: "Refund not received",
    claim: "The customer says a refund never came.",
    evidence: ["refundStatus"],
  },
  OTHER: {
    label: "Another reason",
    claim: "The network gave none of its usual reasons.",
    evidence: ["customerCommunication"],
  },
};

export function reasonLabel(code: string): string {
  return disputeReasons[code]?.label ?? code.replaceAll("_", " ").toLowerCase();
}

const twoDays = 2 * 24 * 60 * 60 * 1000;

/** Says in words that an answer is urgent or late. Null when it is neither, or was accepted. */
export function dueWarning({ dueAt, status }: { dueAt: string; status: string }): { late: boolean; text: string } | null {
  if (status === "SUBMITTED") return null;
  const now = new Date();
  const left = Date.parse(dueAt) - now.getTime();
  if (left > twoDays) return null;
  const gap = formatGap(now.toISOString(), dueAt);
  if (left > 0) return { late: false, text: `Due in ${gap}` };
  // The network may hold an answer it never confirmed, so that one is not called late.
  return { late: true, text: status === "SUBMITTING" ? "Not confirmed by this time" : `Overdue by ${gap}` };
}

export type DisputeStage =
  | "undrafted" | "drafted" | "undecided" | "rejected" | "approved" | "unconfirmed" | "refused" | "answered";

type Sendable = { status: string; draftId: string | null; submission: { status: string } | null };

/**
 * The package that the page is about, and the draft to show with it. A new draft withdraws the packages
 * before it, but never one that was sent: then the network's copy counts, and not the newest draft.
 */
export function currentReply<P extends Sendable, D extends { id: string }>(
  packages: P[],
  drafts: D[],
): { frozen: P | null; draft: D | null } {
  const valid = packages.filter((item) => item.status !== "INVALIDATED");
  const sent =
    valid.find((item) => item.submission?.status === "SUCCEEDED") ??
    valid.find((item) => item.submission && item.submission.status !== "FAILED");
  return {
    frozen: sent ?? valid[0] ?? null,
    draft: drafts.find((item) => item.id === sent?.draftId) ?? drafts[0] ?? null,
  };
}

/** What a case waits for. */
export function disputeStage(
  caseStatus: string,
  hasDraft: boolean,
  frozen: { status: string; approvalStatus: string | null } | null,
): DisputeStage {
  if (caseStatus === "SUBMITTED") return "answered";
  if (caseStatus === "SUBMITTING") return "unconfirmed";
  if (!hasDraft) return "undrafted";
  if (!frozen) return "drafted";
  if (caseStatus === "REQUIRES_REVIEW") return "refused";
  if (frozen.approvalStatus === "REJECTED") return "rejected";
  return frozen.status === "APPROVED" ? "approved" : "undecided";
}
