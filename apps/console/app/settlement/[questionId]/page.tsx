import type { Metadata } from "next";
import Link from "next/link";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Digest, Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { fieldLabel } from "@/lib/field-label";
import { accountName, readMerchantAccounts } from "@/lib/merchant-accounts";
import { readRecord, requireEnvironmentId, requireSession } from "@/lib/server-reads";

export const metadata: Metadata = { title: "Settlement answer" };

type Citation = {
  recordType: string;
  recordId: string;
  fieldPaths: string[];
  snapshotSha256: string;
};
type Answer = {
  intent: string;
  numbers: Record<string, number>;
  dates: Record<string, string>;
  calculationSteps: string[];
  citations: Citation[];
  citationsTruncated?: boolean;
  trace: string[];
  narrative: string;
  clarification?: { message: string; supportedIntents: string[] };
};
type QuestionRecord = {
  id: string;
  merchantAccountId: string | null;
  question: string;
  intent: string;
  classification: Record<string, unknown>;
  answerSha256: string | null;
  askedAt: string;
  answeredAt: string | null;
};
// A failed question stores its failure code where an answered one stores the answer.
type Question = QuestionRecord &
  (
    | { status: "FAILED"; answer: { failureCode?: string } | null }
    | { status: "PROCESSING" | "ANSWERED" | "CLARIFICATION"; answer: Answer | null }
  );

// The answer mixes paise with counts, hours and days, and only the names tell them apart.
const isAmount = (field: string) => /(Total|Settlement|Delta|Receivable|Payable)$/.test(field);

export default async function SettlementQuestionPage({
  params,
  searchParams,
}: {
  params: Promise<{ questionId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ questionId }, query] = await Promise.all([params, searchParams]);
  const path = `/settlement/${encodeURIComponent(questionId)}`;
  const session = await requireSession(path, query.environment);
  const environmentId = requireEnvironmentId(query.environment);
  const login = consoleLoginPath(path, environmentId);
  const [item, accounts] = await Promise.all([
    readRecord<Question>(
      `/api/admin/v1/environments/${environmentId}/settlement-questions/${encodeURIComponent(questionId)}`,
      login,
    ),
    readMerchantAccounts(environmentId, login),
  ]);
  const answer = item.status === "FAILED" ? null : item.answer;

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/settlement", environmentId)}>← Questions</Link>
            <h1>{item.question}</h1>
            <p>
              Asked about {accountName(accounts, item.merchantAccountId)} on <Timestamp value={item.askedAt} />
            </p>
          </div>
          <StateBadge state={item.status} />
        </header>
        {item.status === "FAILED" ? (
          <section className="resource-panel" aria-labelledby="answer-failed-title">
            <div className="resource-heading">
              <div>
                <h2 id="answer-failed-title">The question failed</h2>
              </div>
            </div>
            <p>
              No answer or numbers were recorded. Failure code:{" "}
              <code>{item.answer?.failureCode ?? "not recorded"}</code>
            </p>
          </section>
        ) : answer ? (
          <>
            <section className="resource-panel" aria-labelledby="answer-narrative-title">
              <div className="resource-heading">
                <div>
                  <h2 id="answer-narrative-title">Narrative</h2>
                  <p className="resource-note">Validated against the deterministic result</p>
                </div>
              </div>
              <p>{answer.narrative}</p>
            </section>
            {answer.clarification ? (
              <section className="resource-panel" aria-labelledby="answer-clarify-title">
                <div className="resource-heading">
                  <div>
                    <h2 id="answer-clarify-title">Rephrase the question</h2>
                  </div>
                </div>
                <p>{answer.clarification.message}</p>
                <ul>
                  {answer.clarification.supportedIntents.map((intent) => (
                    <li key={intent}>{intent.replaceAll("_", " ").toLowerCase()}</li>
                  ))}
                </ul>
              </section>
            ) : null}
            {Object.keys(answer.numbers).length > 0 ? (
              <section className="resource-panel" aria-labelledby="answer-numbers-title">
                <div className="resource-heading">
                  <div>
                    <h2 id="answer-numbers-title">Numbers</h2>
                  </div>
                </div>
                <div className="table-scroll table-narrow" tabIndex={0} aria-label="Answer numbers">
                  <table className="operations-table">
                    <thead>
                      <tr>
                        <th scope="col">Field</th>
                        <th scope="col" className="numeric">Value</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(answer.numbers).map(([field, value]) => (
                        <tr key={field}>
                          <td>{fieldLabel(field)}</td>
                          <td className="numeric">
                            {isAmount(field) ? <Money paise={value} /> : value.toLocaleString("en-IN")}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            ) : null}
            {answer.calculationSteps.length > 0 ? (
              <section className="resource-panel" aria-labelledby="answer-steps-title">
                <div className="resource-heading">
                  <div>
                    <h2 id="answer-steps-title">Calculation steps</h2>
                  </div>
                </div>
                <ol>
                  {answer.calculationSteps.map((step) => (
                    <li key={step}>{step}</li>
                  ))}
                </ol>
              </section>
            ) : null}
            {answer.citations.length > 0 ? (
              <section className="resource-panel" aria-labelledby="answer-citations-title">
                <div className="resource-heading">
                  <div>
                    <h2 id="answer-citations-title">Citations</h2>
                  </div>
                  <span className="record-count">{answer.citations.length} citations{answer.citationsTruncated ? " (first records only; the totals cover all of them)" : ""}</span>
                </div>
                <div className="table-scroll" tabIndex={0} aria-label="Answer citations">
                  <table className="operations-table">
                    <thead>
                      <tr>
                        <th scope="col">Record</th>
                        <th scope="col">Type</th>
                        <th scope="col">Field paths</th>
                        <th scope="col">Snapshot digest</th>
                      </tr>
                    </thead>
                    <tbody>
                      {answer.citations.map((citation) => (
                        <tr key={`${citation.recordType}-${citation.recordId}`}>
                          <td><code>{citation.recordId}</code></td>
                          <td>{citation.recordType.replaceAll("_", " ")}</td>
                          <td>{citation.fieldPaths.join(", ")}</td>
                          <td><Digest value={citation.snapshotSha256} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            ) : null}
          </>
        ) : (
          <section className="resource-panel" aria-labelledby="answer-pending-title">
            <div className="resource-heading">
              <div>
                <h2 id="answer-pending-title">No answer recorded</h2>
              </div>
            </div>
            <p>This question has not produced an answer yet.</p>
          </section>
        )}
        <section className="resource-panel" aria-labelledby="answer-evidence-title">
          <div className="resource-heading">
            <div>
              <h2 id="answer-evidence-title">Classification</h2>
              <p className="resource-note">Intent: {item.intent.replaceAll("_", " ").toLowerCase()}</p>
            </div>
          </div>
          <SafeJson value={item.classification} />
        </section>
      </main>
    </ConsoleShell>
  );
}
