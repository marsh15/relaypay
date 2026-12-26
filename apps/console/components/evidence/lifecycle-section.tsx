import type { Evidence } from "@/lib/evidence-types";
import { EvidenceSection, Money, StateBadge, Timestamp } from "./shared";

export function LifecycleSection({ evidence }: { evidence: Evidence }) {
  const equation = evidence.paymentIntent.refundAvailability;
  return (
    <EvidenceSection
      id="lifecycle"
      title="Lifecycle and refundable value"
      intro="Durable resource states and the reservation equation used for refund authorization."
    >
      <ol className="timeline">
        <li>
          <span className="timeline-marker" aria-hidden="true" />
          <div>
            <strong>Payment intent created</strong>
            <Timestamp value={evidence.paymentIntent.createdAt} />
          </div>
          <code>{evidence.paymentIntent.id}</code>
        </li>
        {evidence.resources.map((resource) => (
          <li key={resource.id}>
            <span className="timeline-marker" aria-hidden="true" />
            <div>
              <strong>
                {resource.type.charAt(0) + resource.type.slice(1).toLowerCase()} of <Money paise={resource.amount} />
              </strong>
              <StateBadge state={resource.status} />
              {resource.finalizedAt ? <Timestamp value={resource.finalizedAt} /> : null}
            </div>
            <code>{resource.id}</code>
          </li>
        ))}
      </ol>
      <div className="refund-equation" aria-label="Refund availability equation">
        <div>
          <Money paise={equation.captured} />
          <span>captured</span>
        </div>
        <span aria-hidden="true">−</span>
        <div>
          <Money paise={equation.succeededRefunds} />
          <span>succeeded refunds</span>
        </div>
        <span aria-hidden="true">−</span>
        <div>
          <Money paise={equation.reservedRefunds} />
          <span>processing/review reserved</span>
        </div>
        <span aria-hidden="true">=</span>
        <div className="equation-result">
          <Money paise={equation.available} />
          <span>available</span>
        </div>
      </div>
    </EvidenceSection>
  );
}
