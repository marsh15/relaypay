import type { Evidence } from "@/lib/evidence-types";
import { needsRole } from "@/lib/permissions";
import { reviewReason } from "@/lib/review-reasons";
import { RetryLookupButton } from "./retry-lookup-button";
import { AttemptTime, EvidenceSection, StateBadge, Timestamp } from "./shared";

export function ProviderSection({
  evidence,
  csrfToken,
  canOperate,
}: {
  evidence: Evidence;
  csrfToken: string;
  canOperate: boolean;
}) {
  return (
    <EvidenceSection
      id="provider"
      title="Provider send and recovery"
      intro="Canonical request digests, status-only lookups, classifications, and review history."
    >
      <div className="operation-stack">
        {evidence.providerOperations.map((operation) => {
          const attempts = evidence.providerAttempts.filter(
            (attempt) => attempt.operationId === operation.id,
          );
          const history = evidence.operationHistory.filter((item) => item.operationId === operation.id);
          const review =
            operation.status === "REQUIRES_REVIEW"
              ? reviewReason(history.findLast((item) => item.to === "REQUIRES_REVIEW")?.reason)
              : null;
          return (
            <article className="operation-card" key={operation.id} id={operation.id}>
              <header>
                <div>
                  <h3>{operation.id}</h3>
                  <p className="resource-note">{operation.kind}</p>
                </div>
                <StateBadge state={operation.status} />
              </header>
              <dl className="fact-grid">
                <div>
                  <dt>Stable provider key</dt>
                  <dd>{operation.stableProviderKey}</dd>
                </div>
                <div>
                  <dt>Total provider observations</dt>
                  <dd>{operation.attemptCount}</dd>
                </div>
                <div>
                  <dt>Request SHA-256</dt>
                  <dd>{operation.requestSha256 ?? "Not sent"}</dd>
                </div>
                <div>
                  <dt>Terminal response SHA-256</dt>
                  <dd>{operation.responseSha256 ?? "Outcome not yet known"}</dd>
                </div>
              </dl>
              {review ? (
                <p>
                  <strong>{review.label}.</strong> {review.meaning}
                </p>
              ) : null}
              {canOperate ? (
                <RetryLookupButton
                  operationId={operation.id}
                  status={operation.status}
                  csrfToken={csrfToken}
                />
              ) : review ? (
                <p className="supporting-copy">Retrying the status lookup {needsRole.operate}</p>
              ) : null}
              {attempts.length ? (
                <ol className="attempt-list" aria-label={`${operation.kind} provider attempts`}>
                  {attempts.map((attempt) => (
                    <li key={`${attempt.operationId}-${attempt.sequence}`}>
                      <span>{attempt.kind}</span>
                      <AttemptTime from={attempt.startedAt} to={attempt.completedAt} />
                      <strong
                        className={
                          /AMBIGUOUS|PENDING|UNKNOWN/.test(attempt.classification ?? attempt.state)
                            ? "pencilled"
                            : undefined
                        }
                      >
                        {attempt.classification ?? attempt.state}
                      </strong>
                      <code>{attempt.responseSha256 ?? attempt.safeErrorCode ?? "No response bytes"}</code>
                    </li>
                  ))}
                </ol>
              ) : null}
              {history.length ? (
                <details>
                  <summary>Recovery and transition history ({history.length})</summary>
                  <ul className="history-list">
                    {history.map((item, index) => (
                      <li key={`${item.correlationId}-${index}`}>
                        <code>{item.correlationId}</code>
                        <span>
                          <Timestamp value={item.at} /> · {item.from ?? "NEW"} → {item.to} · {item.reason} · {item.actor}
                        </span>
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </article>
          );
        })}
      </div>
    </EvidenceSection>
  );
}
