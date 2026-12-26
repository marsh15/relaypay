import type { Evidence } from "@/lib/evidence-types";
import { needsRole } from "@/lib/permissions";
import { ReplayDeliveryButton } from "./replay-delivery-button";
import { AttemptTime, EvidenceSection, StateBadge, Timestamp } from "./shared";

export function DeliverySection({
  evidence,
  csrfToken,
  canAdminister,
}: {
  evidence: Evidence;
  csrfToken: string;
  canAdminister: boolean;
}) {
  return (
    <EvidenceSection
      id="delivery"
      title="Immutable event and delivery"
      intro="Captured endpoint versions, stable event digests, leased attempts, and receiver acknowledgements."
    >
      <div className="event-stack">
        {evidence.events.map((event) => {
          const recipient = evidence.recipients.find((item) => item.eventId === event.id);
          return (
            <article className="event-card" key={event.id}>
              <header>
                <div>
                  <h3>{event.id}</h3>
                  <p className="resource-note">{event.type}</p>
                </div>
                <span className="immutability-label">Immutable bytes</span>
              </header>
              <dl className="fact-grid">
                <div>
                  <dt>Event SHA-256</dt>
                  <dd>{event.sha256}</dd>
                </div>
                <div>
                  <dt>Occurred</dt>
                  <dd><Timestamp value={event.occurredAt} /></dd>
                </div>
                <div>
                  <dt>Captured endpoint version</dt>
                  <dd>{recipient?.endpointVersionId ?? "Pending recipient snapshot"}</dd>
                </div>
              </dl>
            </article>
          );
        })}
      </div>
      {!canAdminister && evidence.deliveries.length > 0 ? (
        <p className="supporting-copy">Replaying a delivery {needsRole.administer}</p>
      ) : null}
      <div className="delivery-list">
        {evidence.deliveries.map((delivery) => {
          const attempts = evidence.deliveryAttempts.filter(
            (attempt) => attempt.deliveryId === delivery.id,
          );
          return (
            <article key={delivery.id}>
              <header>
                <div>
                  <h3>{delivery.eventType ?? "Unknown event"}</h3>
                  <p><code>{delivery.id}</code></p>
                  <p>
                    {delivery.attemptCount} {delivery.attemptCount === 1 ? "delivery attempt" : "delivery attempts"}
                    {delivery.deliveredAt ? <>, acknowledged <Timestamp value={delivery.deliveredAt} /></> : null}
                  </p>
                </div>
                <StateBadge state={delivery.status} />
              </header>
              {attempts.length ? (
                <ol className="attempt-list" aria-label={`Attempts to deliver ${delivery.eventType} (${delivery.id})`}>
                  {attempts.map((attempt) => (
                    <li key={`${delivery.id}-${attempt.sequence}`}>
                      <span>Attempt {attempt.sequence}</span>
                      <AttemptTime from={attempt.startedAt} to={attempt.completedAt} />
                      <strong>
                        {attempt.safeErrorCode ?? attempt.result}
                        {attempt.httpStatus ? `, HTTP ${attempt.httpStatus}` : null}
                      </strong>
                      <code>{attempt.eventSha256}</code>
                    </li>
                  ))}
                </ol>
              ) : (
                <p>Delivery row pending materialization or first attempt.</p>
              )}
              {canAdminister ? (
                <ReplayDeliveryButton
                  deliveryId={delivery.id}
                  eventType={delivery.eventType}
                  status={delivery.status}
                  csrfToken={csrfToken}
                />
              ) : null}
            </article>
          );
        })}
      </div>
    </EvidenceSection>
  );
}
