import type { Evidence } from "@/lib/evidence-types";
import { keepsAsking, requestNames } from "@/lib/review-reasons";
import { Money, StateBadge } from "./shared";

/** What the customer may see while the result of a request is unknown. */
const consequences: Record<string, string> = {
  AUTHORIZE: "may be held on the customer's account",
  CAPTURE: "may already have been taken from the customer",
  REFUND: "may already be back with the customer",
  VOID: "may already be released to the customer",
};

export function ProofSummary({ evidence }: { evidence: Evidence }) {
  const { amount, status, refundAvailability } = evidence.paymentIntent;
  const { captured, succeededRefunds } = refundAvailability;
  const waiting = status === "REQUIRES_ACTION";
  // The payment's own status says nothing about a request whose result is unknown.
  const open = evidence.providerOperations.findLast((item) =>
    ["PROCESSING", "REQUIRES_REVIEW"].includes(item.status),
  );
  const asking = open?.status === "PROCESSING" || keepsAsking(
    evidence.operationHistory.findLast((item) => item.operationId === open?.id && item.to === "REQUIRES_REVIEW")?.reason,
  );
  const atStake = evidence.resources.find((item) => item.operationId === open?.id)?.amount ?? amount;
  const captureEvents = evidence.events.filter((item) => item.type === "payment.captured.v1");
  const captureEventIds = new Set(captureEvents.map((item) => item.id));
  const counts: Array<[count: number, noun: string]> = [
    [evidence.resources.filter((item) => item.type === "CAPTURE" && item.status === "SUCCEEDED").length, "capture"],
    [evidence.ledger.journals.filter((item) => item.type === "CAPTURE").length, "capture journal"],
    [captureEvents.length, "capture event"],
    [
      evidence.deliveries.filter((item) => captureEventIds.has(item.eventId) && item.status === "DELIVERED").length,
      "delivered capture webhook",
    ],
    [
      evidence.idempotency.filter(
        (item) => item.fingerprintSummary.route_template === "/payment_intents/{payment_intent_id}/capture",
      ).length,
      "capture key",
    ],
  ];
  return (
    <section className="proof-summary" aria-labelledby="proof-summary-title">
      <div className="proof-summary-lead">
        <h2 id="proof-summary-title">
          {waiting
            ? "Waiting for the customer to approve"
            : open
              ? `${requestNames[open.kind] ?? open.kind} result not verified`
              : captured
                ? "Capture finalized"
                : "Payment summary"}
        </h2>
        <div className="proof-summary-state">
          <StateBadge state={status} />
          {captured ? (
            <p>
              <Money paise={captured} /> captured
              {captured < amount ? <> of <Money paise={amount} /> ordered</> : null}
              {succeededRefunds ? <>, <Money paise={succeededRefunds} /> refunded</> : null}
            </p>
          ) : (
            <p><Money paise={amount} /> ordered, nothing captured</p>
          )}
        </div>
      </div>
      <ul className="proof-metrics" aria-label="Evidence counts">
        {counts.map(([count, noun]) => (
          <li key={noun}>
            <strong>{count}</strong>
            <span>{count === 1 ? noun : `${noun}s`}</span>
          </li>
        ))}
      </ul>
      {open && !waiting ? (
        <div className="callout callout-waiting">
          <p>
            <Money paise={atStake} /> {consequences[open.kind] ?? "may have moved"}.{" "}
            {asking
              ? "RelayPay keeps asking the provider."
              : "RelayPay does not ask again by itself, so a person has to ask the provider."}{" "}
            <a href={`#${open.id}`}>See what was sent</a>
          </p>
        </div>
      ) : null}
    </section>
  );
}
