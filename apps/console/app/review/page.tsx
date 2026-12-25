import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { EnvironmentPicker } from "@/components/environment-picker";
import { RetryLookupButton } from "@/components/evidence/retry-lookup-button";
import { Money, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { contradiction, evidencePath } from "@/lib/contradictions";
import { countOf, readContradictions, readReviewQueue } from "@/lib/review-queue";
import { reviewReason } from "@/lib/review-reasons";
import { requireSession, selectEnvironment } from "@/lib/server-reads";
import { ResolveContradiction } from "./resolve-contradiction";

export const metadata: Metadata = { title: "Review queue" };

const kinds: Record<string, string> = {
  AUTHORIZE: "Authorisation",
  CAPTURE: "Capture",
  REFUND: "Refund",
  VOID: "Void",
};

export default async function ReviewQueuePage({
  searchParams,
}: {
  searchParams: Promise<{ environment?: QueryValue; after?: string }>;
}) {
  const query = await searchParams;
  const session = await requireSession("/review", query.environment);
  const login = consoleLoginPath("/review", query.environment);
  const { environments, environment } = await selectEnvironment(query.environment, login);
  const canOperate = permissionsFor(session.organisationRole).operate;
  const [[operations, payouts], contradictions] = environment
    ? await Promise.all([
        readReviewQueue(environment.id, login, query.after),
        readContradictions(environment.id, login),
      ])
    : [[null, null], null];
  const queue = `/review?environment=${environment?.id}`;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>Review queue</h1>
            <p>What RelayPay sent but could not verify. Nothing here is assumed paid or failed.</p>
          </div>
          <EnvironmentPicker environments={environments} selected={environment} />
        </header>
        {!environment ? (
          <div className="resource-empty" role="status">
            <h3>No active environments</h3>
            <p>Create an organisation environment before opening the review queue.</p>
          </div>
        ) : null}
        {environment ? (
          <section className="resource-panel" aria-labelledby="review-operations-title">
            <div className="resource-heading">
              <div>
                <h2 id="review-operations-title">Provider operations</h2>
                <p className="resource-note">
                  A status lookup asks the provider how the operation ended and never sends it again.
                  Only a verified answer closes it. If one stays here while the provider is reachable,
                  ask the provider.
                </p>
              </div>
              {operations ? (
                <span className="record-count">{countOf(operations, "operation")}</span>
              ) : null}
            </div>
            {canOperate ? null : (
              <p className="supporting-copy">Retrying a status lookup {needsRole.operate}</p>
            )}
            {operations === null ? (
              <div className="callout callout-danger" role="alert">
                Provider operations are temporarily unavailable.
              </div>
            ) : null}
            {operations?.data.length === 0 ? (
              <div className="resource-empty" role="status">
                <h3>No operation waits for review</h3>
                <p>An operation appears here when RelayPay cannot verify its result by itself.</p>
              </div>
            ) : null}
            {operations?.data.length ? (
              <ul className="review-list">
                {operations.data.map((operation) => {
                  const reason = reviewReason(operation.reviewReason);
                  return (
                    <li key={operation.id}>
                      <div>
                        <h3>
                          {kinds[operation.kind] ?? operation.kind} of <Money paise={operation.amount} />
                        </h3>
                        <p>
                          <strong>{reason.label}.</strong> {reason.meaning}
                        </p>
                        <dl className="review-facts">
                          <div>
                            <dt>Payment</dt>
                            <dd>
                              <Link href={withEnvironment(`/payments/${operation.paymentIntentId}`, environment.id)}>
                                {operation.paymentIntentId}
                              </Link>
                            </dd>
                          </div>
                          <div>
                            <dt>Sent</dt>
                            <dd>{operation.lastSentAt ? <Timestamp value={operation.lastSentAt} /> : "Not sent"}</dd>
                          </div>
                          <div>
                            <dt>Attempts</dt>
                            <dd>{operation.attemptCount}</dd>
                          </div>
                          <div>
                            <dt>Reason code</dt>
                            <dd>{operation.reviewReason ?? "—"}</dd>
                          </div>
                        </dl>
                      </div>
                      {canOperate ? (
                        <RetryLookupButton
                          operationId={operation.id}
                          status={operation.status}
                          csrfToken={session.csrfToken}
                          refresh={false}
                        />
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            ) : null}
            <div className="pagination-actions">
              {query.after ? (
                <Link className="button button-secondary" href={queue}>First page</Link>
              ) : (
                <span />
              )}
              {operations?.nextCursor ? (
                <Link
                  className="button button-primary"
                  href={`${queue}&after=${encodeURIComponent(operations.nextCursor)}`}
                >
                  Next page
                </Link>
              ) : null}
            </div>
          </section>
        ) : null}
        {environment ? (
          <section className="resource-panel" aria-labelledby="review-payouts-title">
            <div className="resource-heading">
              <div>
                <h2 id="review-payouts-title">Payouts waiting for the bank</h2>
                <p className="resource-note">
                  RelayPay looks these up again by itself, less often the longer they wait. Nobody has to act.
                </p>
              </div>
              {payouts ? <span className="record-count">{countOf(payouts, "payout")}</span> : null}
            </div>
            {payouts === null ? (
              <div className="callout callout-danger" role="alert">
                Payouts are temporarily unavailable.
              </div>
            ) : null}
            {payouts?.data.length === 0 ? (
              <div className="resource-empty" role="status">
                <h3>No payout waits for the bank</h3>
                <p>A payout appears here while the bank has not said how it ended.</p>
              </div>
            ) : null}
            {payouts?.data.length ? (
              <ul className="review-list">
                {payouts.data.map((payout) => {
                  const reason = reviewReason(payout.reviewReason);
                  return (
                    <li key={payout.id}>
                      <div>
                        <h3>
                          <Money paise={payout.amount} /> to {payout.beneficiaryName}
                        </h3>
                        <p>
                          <strong>{reason.label}.</strong> {reason.meaning}
                        </p>
                        <dl className="review-facts">
                          <div>
                            <dt>Payout</dt>
                            <dd>{payout.id}</dd>
                          </div>
                          <div>
                            <dt>Created</dt>
                            <dd><Timestamp value={payout.createdAt} /></dd>
                          </div>
                          <div>
                            <dt>Reason code</dt>
                            <dd>{payout.reviewReason ?? "—"}</dd>
                          </div>
                        </dl>
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : null}
            {payouts?.nextCursor ? (
              <p className="supporting-copy">
                These are the newest.{" "}
                <Link href={`/operations?environment=${environment.id}&resource=payouts&status=REQUIRES_REVIEW`}>
                  See every payout in review
                </Link>
              </p>
            ) : null}
          </section>
        ) : null}
        {environment ? (
          <section className="resource-panel" aria-labelledby="review-contradictions-title">
            <div className="resource-heading">
              <div>
                <h2 id="review-contradictions-title">Contradicted results</h2>
                <p className="resource-note">
                  Finished here before the evidence said otherwise. RelayPay changes nothing by itself: settle
                  each one with the provider or the bank, then record here what was done.{" "}
                  <Link href={`/operations?environment=${environment.id}&resource=contradictions&status=RESOLVED`}>
                    See the resolved ones
                  </Link>
                </p>
              </div>
              {contradictions ? (
                <span className="record-count">{countOf(contradictions, "result")}</span>
              ) : null}
            </div>
            {contradictions === null ? (
              <div className="callout callout-danger" role="alert">
                Contradicted results are temporarily unavailable.
              </div>
            ) : null}
            {contradictions?.data.length === 0 ? (
              <div className="resource-empty" role="status">
                <h3>No contradicted result is open</h3>
                <p>An entry appears here when signed evidence disagrees with a finished result.</p>
              </div>
            ) : null}
            {contradictions?.data.length ? (
              <ul className="review-list">
                {contradictions.data.map((entry) => {
                  const { label, meaning } = contradiction(entry);
                  const path = evidencePath(entry);
                  return (
                    <li key={entry.id}>
                      <div>
                        <h3>{label}</h3>
                        <p>{meaning}</p>
                        <dl className="review-facts">
                          <div>
                            <dt>Record</dt>
                            <dd>
                              {path ? (
                                <Link href={withEnvironment(path, environment.id)}>{entry.targetId}</Link>
                              ) : (
                                entry.targetId
                              )}
                            </dd>
                          </div>
                          <div>
                            <dt>Found</dt>
                            <dd><Timestamp value={entry.createdAt} /></dd>
                          </div>
                          {entry.details.amount ? (
                            <div>
                              <dt>Amount</dt>
                              <dd><Money paise={entry.details.amount} /></dd>
                            </div>
                          ) : null}
                        </dl>
                        {canOperate ? (
                          <ResolveContradiction
                            path={`/api/admin/v1/environments/${environment.id}/contradictions/${entry.id}/resolve`}
                            csrfToken={session.csrfToken}
                          />
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : null}
            {!canOperate && contradictions?.data.length ? (
              <p className="supporting-copy">Recording what was done {needsRole.operate}</p>
            ) : null}
            {contradictions?.nextCursor ? (
              <p className="supporting-copy">
                These are the newest.{" "}
                <Link href={`/operations?environment=${environment.id}&resource=contradictions&status=OPEN`}>
                  See every contradicted result
                </Link>
              </p>
            ) : null}
          </section>
        ) : null}
      </main>
    </ConsoleShell>
  );
}
