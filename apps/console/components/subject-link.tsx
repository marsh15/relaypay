import Link from "next/link";
import { withEnvironment } from "@/lib/console-redirect";

/** The payment or payout that a journal, balance entry or delivery is about. */
export type Subject = {
  paymentIntentId: string | null;
  merchantReference?: string | null;
  payoutId: string | null;
};

export function SubjectLink({ subject, environmentId }: { subject: Subject; environmentId: string }) {
  const { paymentIntentId, merchantReference, payoutId } = subject;
  if (paymentIntentId) {
    return (
      <Link href={withEnvironment(`/payments/${paymentIntentId}`, environmentId)}>
        {merchantReference ?? <code>{paymentIntentId}</code>}
      </Link>
    );
  }
  if (payoutId) {
    return (
      <>
        <Link href={`/operations?environment=${environmentId}&resource=payouts`}>Payout</Link>
        <div><code>{payoutId}</code></div>
      </>
    );
  }
  return "—";
}
