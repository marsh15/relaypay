import type { Metadata } from "next";
import Link from "next/link";
import { NextStep } from "@/components/casework/next-step";
import {
  actionWords,
  channelWords,
  declineWords,
  endingWords,
  isUnanswered,
  resultWords,
  type RecoveryAction,
} from "@/components/casework/recovery";
import { Coded, counted, joined } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { locateEnvironment, readRecord, requireSession } from "@/lib/server-reads";
import { StartAction, StartCharge, StopRecovery } from "./recovery-actions";

export const metadata: Metadata = { title: "Recovery case" };

type RecoveryCase = {
  id: string;
  status: string;
  classification: string;
  terminationReason: string | null;
  customer: { merchantCustomerReference: string; displayName: string | null };
  failedAttempt: { id: string; code: string; occurredAt: string };
  subscription: { id: string; planReference: string; consentChannels: string[] };
  invoice: { id: string; amount: number; status: string };
  actions: RecoveryAction[];
};

/** What happens next, or how the case ended. */
function NextAction({ item, waiting }: { item: RecoveryCase; waiting: RecoveryAction[] }) {
  const unanswered = waiting.filter(isUnanswered).length;
  const next = waiting.find((action) => !isUnanswered(action));
  const open = unanswered
    ? ` ${counted(unanswered, "action")} already sent still ${unanswered === 1 ? "has" : "have"} no final answer.`
    : "";
  if (item.status !== "SCHEDULED") {
    return <>Recovery has ended: {endingWords(item.terminationReason ?? "")}. Nothing more is charged or sent.{open}</>;
  }
  if (!next) return <>Nothing more is planned. The case closes when the time allowed for recovery runs out.{open}</>;
  const words = actionWords(next, item.invoice.amount);
  return (
    <>
      Next: {words.charAt(0).toLowerCase()}{words.slice(1)},{" "}
      {next.due ? "which is due now" : <>on <Timestamp value={next.scheduledFor} /></>}. RelayPay does this by itself.
      {open}
    </>
  );
}

/** What an opt-out cancels, counted from the actions that are still scheduled. */
function StopConsequence({ waiting }: { waiting: RecoveryAction[] }) {
  const planned = waiting.filter((action) => !isUnanswered(action));
  const messages = planned.filter((action) => action.type === "MESSAGE").length;
  const charges = planned.length - messages;
  const cancelled = [
    messages ? counted(messages, "message") : "",
    charges ? counted(charges, "payment retry", "payment retries") : "",
  ].filter(Boolean);
  return (
    <>
      <p>
        {cancelled.length ? `Cancels ${joined(cancelled)}.` : "Nothing is planned any more, so this only closes the case."}{" "}
        It cannot be undone. If a later charge is declined, a new recovery starts for that invoice.
      </p>
      {waiting.length > planned.length ? (
        <p>What was already sent is not called back. RelayPay still records how it ended.</p>
      ) : null}
    </>
  );
}

export default async function RecoveryCasePage({
  params,
  searchParams,
}: {
  params: Promise<{ caseId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ caseId }, query] = await Promise.all([params, searchParams]);
  const path = `/recovery/${encodeURIComponent(caseId)}`;
  const session = await requireSession(path, query.environment);
  const record = (id: string) => `/api/admin/v1/environments/${id}/recovery-cases/${encodeURIComponent(caseId)}`;
  const environmentId = await locateEnvironment(query.environment, path, record);
  const environmentPath = `/api/admin/v1/environments/${environmentId}`;
  const item = await readRecord<RecoveryCase>(record(environmentId), consoleLoginPath(path, environmentId));
  const { customer, failedAttempt, invoice, subscription } = item;
  const operate = permissionsFor(session.organisationRole).operate;
  const name = customer.displayName ?? customer.merchantCustomerReference;
  const finished = item.actions.filter(({ status }) => status === "EXECUTED" || status === "CANCELLED");
  const waiting = item.actions
    .filter((action) => !finished.includes(action))
    .sort((a, b) => Date.parse(a.scheduledFor) - Date.parse(b.scheduledFor));
  const startable = operate && waiting.some((action) => action.due);

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/recovery", environmentId)}>← Recovery cases</Link>
            <h1>{name}</h1>
            <p>
              A charge of <Money paise={invoice.amount} /> was declined: {declineWords(failedAttempt.code)}.{" "}
              <StateBadge state={item.status} />
            </p>
          </div>
          <dl className="review-facts">
            <div><dt>Case</dt><dd>{item.id}</dd></div>
          </dl>
        </header>

        <div className="case-leaves">
          <section className="resource-panel" aria-labelledby="failure-title">
            <div className="resource-heading"><div><h2 id="failure-title">What failed</h2></div></div>
            <dl className="fact-grid case-facts">
              <div>
                <dt>Customer</dt>
                <dd>
                  {name}
                  {customer.displayName ? <div><code>{customer.merchantCustomerReference}</code></div> : null}
                </dd>
              </div>
              <div>
                <dt>Amount</dt>
                <dd><Money paise={invoice.amount} /></dd>
              </div>
              <div>
                <dt>Plan</dt>
                <dd>{subscription.planReference}<div><code>{subscription.id}</code></div></dd>
              </div>
              <div>
                <dt>Declined</dt>
                <dd>
                  <Timestamp value={failedAttempt.occurredAt} />
                  <div><code className="case-code">{failedAttempt.code}</code></div>
                </dd>
              </div>
              <div>
                <dt>Consents to</dt>
                <dd>
                  {subscription.consentChannels.length
                    ? joined(subscription.consentChannels.map(channelWords))
                    : "No messages on any channel"}
                </dd>
              </div>
              <div>
                <dt>Invoice</dt>
                <dd>
                  <StateBadge state={invoice.status} />
                  <div><code>{invoice.id}</code></div>
                </dd>
              </div>
            </dl>
          </section>

          <div>
            <section className="resource-panel" aria-labelledby="scheduled-actions-title">
              <div className="resource-heading">
                <div>
                  <h2 id="scheduled-actions-title">Scheduled actions</h2>
                </div>
              </div>
              <NextStep stage={`${item.status} ${waiting.map(({ id, status }) => id + status).join()}`}>
                <NextAction item={item} waiting={waiting} />
              </NextStep>
              {waiting.length ? (
                <div className="table-scroll" tabIndex={0} aria-label="Scrollable scheduled actions">
                  <table className="operations-table">
                    <thead>
                      <tr>
                        <th scope="col">Planned for</th>
                        <th scope="col">What happens</th>
                        <th scope="col">State</th>
                        {startable ? <th scope="col">Start it here</th> : null}
                      </tr>
                    </thead>
                    <tbody>
                      {waiting.map((action) => {
                        const execute = `${environmentPath}/recovery-actions/${action.id}/execute`;
                        const charge = action.type === "PAYMENT_RETRY" && !isUnanswered(action);
                        return (
                          <tr key={action.id}>
                            <th scope="row"><Timestamp value={action.scheduledFor} /></th>
                            <td>{actionWords(action, invoice.amount)}</td>
                            <td><StateBadge state={action.status} /></td>
                            {startable ? (
                              <td>
                                {!action.due ? "Not due yet" : charge ? (
                                  <StartCharge path={execute} csrfToken={session.csrfToken} customer={name} amount={invoice.amount} />
                                ) : (
                                  <StartAction
                                    path={execute}
                                    csrfToken={session.csrfToken}
                                    label={isUnanswered(action) ? "Ask how it ended" : "Send it now"}
                                  />
                                )}
                              </td>
                            ) : null}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : null}
              {operate || item.status !== "SCHEDULED" ? null : (
                <p className="supporting-copy">Stopping recovery {needsRole.operate}</p>
              )}
              <StopRecovery
                path={`${environmentPath}/recovery-cases/${item.id}/opt-outs`}
                csrfToken={session.csrfToken}
                customer={name}
                offered={operate && item.status === "SCHEDULED"}
              >
                <StopConsequence waiting={waiting} />
              </StopRecovery>
            </section>

            <section className="resource-panel" aria-labelledby="finished-actions-title">
              <div className="resource-heading">
                <div>
                  <h2 id="finished-actions-title">What already happened</h2>
                </div>
              </div>
              {finished.length ? (
                <div className="table-scroll" tabIndex={0} aria-label="Scrollable finished actions">
                  <table className="operations-table">
                    <thead>
                      <tr>
                        <th scope="col">Planned for</th>
                        <th scope="col">What was planned</th>
                        <th scope="col">How it ended</th>
                      </tr>
                    </thead>
                    <tbody>
                      {finished.map((action) => (
                        <tr key={action.id}>
                          <th scope="row"><Timestamp value={action.scheduledFor} /></th>
                          <td>{actionWords(action, invoice.amount)}</td>
                          <td>
                            {resultWords(action, invoice.amount)}
                            {action.responseCode ? <div><Coded code={action.responseCode}>{null}</Coded></div> : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="resource-empty" role="status">
                  <h3>{item.status === "SCHEDULED" || waiting.length ? "Nothing yet" : "Nothing was charged or sent"}</h3>
                  <p>
                    {item.status === "SCHEDULED"
                      ? "A charge or a message appears here once it was made or cancelled."
                      : waiting.length
                        ? "What was sent appears here once its final answer is known."
                        : "No charge and no message was allowed."}
                  </p>
                </div>
              )}
            </section>
          </div>
        </div>
        <SafeJson value={item} label="The whole case as JSON" />
      </main>
    </ConsoleShell>
  );
}
