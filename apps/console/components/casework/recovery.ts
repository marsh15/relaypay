import { formatRupees } from "@/lib/format-money";

export type RecoveryAction = {
  id: string;
  sequence: number;
  type: "PAYMENT_RETRY" | "MESSAGE";
  channel: string | null;
  status: string;
  scheduledFor: string;
  due: boolean;
  responseCode: string | null;
};

const channels: Record<string, string> = { EMAIL: "e-mail", WHATSAPP: "WhatsApp", IN_APP: "in-app message" };

export function channelWords(channel: string): string {
  return channels[channel] ?? channel.replaceAll("_", " ").toLowerCase();
}

/** Why a charge was declined, after "declined:" (packages/relaypay/subscriptions/policy.py). */
const declines: Record<string, string> = {
  INSUFFICIENT_FUNDS: "not enough money on the account",
  TEMPORARY_DECLINE: "refused for now, without a lasting reason",
  DO_NOT_HONOUR: "refused by the bank without a reason",
  LOST_OR_STOLEN: "the payment method was reported lost or stolen",
  AUTHENTICATION_REQUIRED: "the customer has to authenticate",
  EXPIRED_METHOD: "the payment method has expired",
};

export function declineWords(code: string): string {
  return declines[code] ?? code.replaceAll("_", " ").toLowerCase();
}

/** What a decline still allows. This is all that the list knows about it. */
const classifications: Record<string, string> = {
  RETRYABLE_SOFT_DECLINE: "May be charged again",
  NON_RETRYABLE_HARD_DECLINE: "Must not be charged again",
  AUTHENTICATION_REQUIRED: "Customer has to authenticate",
  EXPIRED_METHOD: "Payment method expired",
};

export function classificationWords(code: string): string {
  return classifications[code] ?? code.replaceAll("_", " ").toLowerCase();
}

/** Why a case ended, and so why its waiting actions were cancelled. */
const endings: Record<string, string> = {
  PAYMENT_SUCCEEDED: "the invoice was paid",
  CUSTOMER_OPT_OUT: "the customer opted out",
  NON_RETRYABLE_FAILURE: "the decline does not allow another charge",
  UNCLASSIFIED_FAILURE: "the decline could not be classified",
  NO_CONSENTED_ACTION: "the customer consented to no channel, and the decline allows no charge",
  POLICY_EXPIRED: "the time allowed for recovery ran out",
  PAYMENT_RETRIES_EXHAUSTED: "every charge the policy allows was declined",
  NOT_FOUND: "it was never received",
};

export function endingWords(reason: string): string {
  return endings[reason] ?? reason.replaceAll("_", " ").toLowerCase();
}

export function actionWords({ type, channel }: RecoveryAction, amount: number): string {
  if (type === "PAYMENT_RETRY") return `Charge ${formatRupees(amount)} again`;
  return channel === "IN_APP" ? "Show an in-app message" : `Send a message by ${channelWords(channel ?? "MESSAGE")}`;
}

/** An action that was sent and has no final answer. It is only ever looked up, never sent again. */
export function isUnanswered({ status }: RecoveryAction): boolean {
  return status === "EXECUTING" || status === "AMBIGUOUS";
}

/** How an action ended, or what it waits for. */
export function resultWords({ type, status, responseCode }: RecoveryAction, amount: number): string {
  if (status === "CANCELLED") return `Not sent, because ${endingWords(responseCode ?? "POLICY_EXPIRED")}`;
  if (status !== "EXECUTED") return "No final answer yet";
  if (responseCode === "CAPTURED") return `Paid: the customer was charged ${formatRupees(amount)}`;
  if (responseCode === "DELIVERED") return "Delivered";
  return type === "PAYMENT_RETRY" ? `Declined: ${declineWords(responseCode ?? "")}` : "Not delivered";
}
