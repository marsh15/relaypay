import type { Metadata } from "next";
import Link from "next/link";
import { NextStep } from "@/components/casework/next-step";
import { checkWords, codeWords, dispositions, escalationWords, siteName } from "@/components/casework/risk";
import { Coded, counted, Line } from "@/components/casework/words";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Digest, StateBadge, Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, withEnvironment, type QueryValue } from "@/lib/console-redirect";
import { needsRole, permissionsFor } from "@/lib/permissions";
import { locateEnvironment, readRecord, requireSession } from "@/lib/server-reads";
import { AnnotationForm, EscalationDecision } from "./actions";

export const metadata: Metadata = { title: "Risk review" };

type Version = {
  id: string;
  version: number;
  totalScore: number;
  completeness: number;
  domain: number;
  category: number;
  pricing: number;
  claims: number;
  severity: string;
  confidence: string;
  hardStop: boolean;
  reviewSha256: string;
};
type Finding = {
  id: string;
  checkKey: string;
  classification: string;
  severity: string;
  confidence: string;
  detail: string;
  quote: string | null;
  sourcePath: string | null;
  hardStop: boolean;
};
type Escalation = {
  reason: string;
  status: string;
  disposition: string | null;
  dispositionNote: string | null;
  dispositionedBy: string | null;
  dispositionedAt: string | null;
};
type Annotation = { id: string; note: string; author: string | null; createdAt: string };
type Review = {
  id: string;
  status: string;
  siteRef: string;
  snapshotSha256: string | null;
  versions: Version[];
  findings: Finding[];
  escalation: Escalation | null;
  annotations: Annotation[];
};

/** What the review waits for, or why it waits for nothing. */
function reviewSummary({ status, escalation }: Review): string {
  if (status === "PENDING") return "The review has not finished.";
  if (!escalation) return "The review is finished, and nothing in it needs a decision.";
  return escalation.status === "OPEN"
    ? `A person has to decide, because ${escalationWords(escalation.reason)}.`
    : `A person had to decide, because ${escalationWords(escalation.reason)}.`;
}

function Severity({ value }: { value: string }) {
  return <td className={`severity severity-${value.toLowerCase()}`}>{value}</td>;
}

function HardStop({ value }: { value: boolean }) {
  return <td className={value ? "severity severity-critical" : undefined}>{value ? "Yes" : "No"}</td>;
}

export default async function RiskReviewPage({
  params,
  searchParams,
}: {
  params: Promise<{ reviewId: string }>;
  searchParams: Promise<{ environment?: QueryValue }>;
}) {
  const [{ reviewId }, query] = await Promise.all([params, searchParams]);
  const path = `/risk/${encodeURIComponent(reviewId)}`;
  const session = await requireSession(path, query.environment);
  const record = (id: string) => `/api/admin/v1/environments/${id}/risk-reviews/${encodeURIComponent(reviewId)}`;
  const environmentId = await locateEnvironment(query.environment, path, record);
  const item = await readRecord<Review>(record(environmentId), consoleLoginPath(path, environmentId));
  const { operate, decide } = permissionsFor(session.organisationRole);
  const { escalation } = item;
  const latest = item.versions.at(-1);
  const found = item.findings.filter(({ classification }) => classification !== "NONE");
  const passed = item.findings.filter(({ classification }) => classification === "NONE");

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <Link className="back-link" href={withEnvironment("/risk", environmentId)}>← Risk reviews</Link>
            <h1>{siteName(item.siteRef)}</h1>
            <p>{reviewSummary(item)} <StateBadge state={item.status} /></p>
          </div>
          <dl className="review-facts">
            <div><dt>Review</dt><dd>{item.id}</dd></div>
            <div><dt>Site</dt><dd>{item.siteRef}</dd></div>
          </dl>
        </header>

        {escalation ? (
          <section className="resource-panel" aria-labelledby="risk-escalation-title">
            <div className="resource-heading">
              <div><h2 id="risk-escalation-title">Escalation</h2></div>
            </div>
            <NextStep stage={escalation.status}>
              {escalation.status !== "OPEN"
                ? "This is decided, and a decision cannot be changed."
                : decide
                  ? "Read the findings below, then decide what happens with this merchant."
                  : `The merchant waits for a decision. Deciding ${needsRole.decide}`}
            </NextStep>
            {escalation.disposition ? (
              <dl className="case-lines">
                <Line label="Decision">
                  <Coded code={escalation.disposition}>
                    {dispositions[escalation.disposition] ?? codeWords(escalation.disposition)}
                  </Coded>
                </Line>
                <Line label="Decided by">
                  {escalation.dispositionedBy ?? "An unknown person"}
                  {escalation.dispositionedAt ? <>, <Timestamp value={escalation.dispositionedAt} /></> : null}
                </Line>
                <Line label="Reason">{escalation.dispositionNote ?? "None given"}</Line>
              </dl>
            ) : decide ? (
              <EscalationDecision path={record(environmentId)} csrfToken={session.csrfToken} />
            ) : null}
          </section>
        ) : null}

        <section className="resource-panel" aria-labelledby="risk-findings-title">
          <div className="resource-heading">
            <div>
              <h2 id="risk-findings-title">Findings</h2>
              <p className="resource-note">Any hard stop needs a decision, whatever the score is</p>
            </div>
            <span className="record-count">{counted(found.length, "finding")}</span>
          </div>
          {found.length ? (
            <div className="table-scroll" tabIndex={0} aria-label="Risk findings">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Finding</th>
                    <th scope="col">On the site</th>
                    <th scope="col">Hard stop</th>
                    <th scope="col">Severity</th>
                    <th scope="col">Confidence</th>
                    <th scope="col">Found by</th>
                  </tr>
                </thead>
                <tbody>
                  {found.map((finding) => (
                    <tr key={finding.id}>
                      <th scope="row">
                        {codeWords(finding.classification)}
                        <div><code>{finding.classification}</code></div>
                      </th>
                      <td>{finding.quote ? <q>{finding.quote}</q> : finding.detail}</td>
                      <HardStop value={finding.hardStop} />
                      <Severity value={finding.severity} />
                      <td>{finding.confidence}</td>
                      <td>
                        {checkWords(finding.checkKey)}
                        {finding.sourcePath ? <div>in <code>{finding.sourcePath}</code></div> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="resource-empty" role="status">
              <h3>{passed.length ? "Nothing found" : "No findings yet"}</h3>
              <p>{passed.length ? "Every check passed." : "No check has run so far."}</p>
            </div>
          )}
          {passed.length ? (
            <details className="case-more">
              <summary>{counted(passed.length, "check")} passed</summary>
              <div className="table-scroll table-narrow" tabIndex={0} aria-label="Passed checks">
                <table className="operations-table">
                  <thead><tr><th scope="col">Check</th><th scope="col">Result</th></tr></thead>
                  <tbody>
                    {passed.map((finding) => (
                      <tr key={finding.id}>
                        <th scope="row">{checkWords(finding.checkKey)}</th>
                        <td>{finding.detail}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          ) : null}
        </section>

        {latest ? (
          <section className="resource-panel" aria-labelledby="risk-score-title">
            <div className="resource-heading">
              <div>
                <h2 id="risk-score-title">Score breakdown</h2>
                <p className="resource-note">More points mean more risk</p>
              </div>
            </div>
            <div className="table-scroll" tabIndex={0} aria-label="Score breakdown">
              <table className="operations-table">
                <thead>
                  <tr>
                    <th scope="col">Version</th>
                    <th scope="col">Completeness</th>
                    <th scope="col">Domain</th>
                    <th scope="col">Category</th>
                    <th scope="col">Pricing</th>
                    <th scope="col">Claims</th>
                    <th scope="col" className="numeric">Total risk</th>
                    <th scope="col">Severity</th>
                    <th scope="col">Confidence</th>
                    <th scope="col">Hard stop</th>
                  </tr>
                </thead>
                <tbody>
                  {item.versions.map((version) => (
                    <tr key={version.id}>
                      <th scope="row">{version.version}</th>
                      <td>{version.completeness}/20</td>
                      <td>{version.domain}/20</td>
                      <td>{version.category}/30</td>
                      <td>{version.pricing}/15</td>
                      <td>{version.claims}/15</td>
                      <td className="numeric">{version.totalScore}/100</td>
                      <Severity value={version.severity} />
                      <td>{version.confidence}</td>
                      <HardStop value={version.hardStop} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <dl className="case-lines case-digests">
              <Line label="Review SHA-256"><Digest value={latest.reviewSha256} /></Line>
              {item.snapshotSha256 ? <Line label="Site SHA-256"><Digest value={item.snapshotSha256} /></Line> : null}
            </dl>
          </section>
        ) : null}

        <section className="resource-panel">
          <div className="resource-heading">
            <div>
              <h2>Annotations</h2>
              <p className="resource-note">Oldest first. An annotation changes no finding and no score</p>
            </div>
          </div>
          {item.annotations.length ? (
            <ol className="case-notes">
              {item.annotations.map((annotation) => (
                <li key={annotation.id}>
                  <p>{annotation.note}</p>
                  <p className="resource-note">
                    {annotation.author ?? "An unknown person"}, <Timestamp value={annotation.createdAt} />
                  </p>
                </li>
              ))}
            </ol>
          ) : (
            <p className="supporting-copy">Nobody has written one yet.</p>
          )}
          {operate ? (
            <AnnotationForm path={record(environmentId)} csrfToken={session.csrfToken} />
          ) : (
            <p className="supporting-copy">Adding one {needsRole.operate}</p>
          )}
        </section>
        <SafeJson value={item} label="The whole review as JSON" />
      </main>
    </ConsoleShell>
  );
}
