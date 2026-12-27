import Link from "next/link";
import { countOf, readReviewQueue } from "@/lib/review-queue";

/** Tells the operator that provider operations wait for a person. Silent when none do. */
export async function ReviewNotice({
  environmentId,
  loginPath,
}: {
  environmentId: string;
  loginPath: string;
}) {
  const [operations, payouts] = await readReviewQueue(environmentId, loginPath);
  if (operations?.data.length === 0) return null;
  const queue = <Link href={`/review?environment=${environmentId}`}>Open the review queue</Link>;
  if (!operations) {
    return (
      <aside className="callout callout-waiting" aria-label="Waiting for review">
        <p>RelayPay could not check what waits for review. {queue}</p>
      </aside>
    );
  }
  return (
    <aside className="callout callout-waiting" aria-label="Waiting for review">
      <p>
        <strong>
          {countOf(operations, "provider operation waits", "provider operations wait")} for review.
        </strong>{" "}
        {queue}
      </p>
      {payouts?.data.length ? (
        <p className="resource-note">
          {countOf(payouts, "payout waits", "payouts wait")} for the bank. RelayPay looks{" "}
          {payouts.data.length === 1 ? "it" : "them"} up again by itself.
        </p>
      ) : null}
    </aside>
  );
}
