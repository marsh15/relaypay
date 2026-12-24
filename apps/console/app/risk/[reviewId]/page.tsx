import type { Metadata } from "next";
import { ConsoleShell } from "@/components/console-shell";
import { Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { permissionsFor } from "@/lib/permissions";
import { readRecord, requireEnvironmentId, requireSession } from "@/lib/server-reads";
import { RiskActions } from "./actions";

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
  type: string;
  checkKey: string;
  classification: string;
  severity: string;
  confidence: string;
  detail: string;
  quote: string | null;
  sourcePath: string | null;
  snapshotSha256: string;
  hardStop: boolean;
};
type Escalation = {
  id: string;
  reason: string;
  status: string;
  disposition: string | null;
  dispositionNote: string | null;
  dispositionedAt: string | null;
};
type Review = {
  id: string;
  status: string;
  siteRef: string;
  snapshotSha256: string | null;
  scoreVersion: number;
  versions: Version[];
  findings: Finding[];
  escalation: Escalation | null;
};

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
  const environmentId = requireEnvironmentId(query.environment);
  const item = await readRecord<Review>(
    `/api/admin/v1/environments/${environmentId}/risk-reviews/${encodeURIComponent(reviewId)}`,
    consoleLoginPath(path, environmentId),
  );
  const latest = item.versions[item.versions.length - 1];

  return (
    <ConsoleShell session={session}>
      <main id="main-content" className="page page-operations">
        <header className="operations-header">
          <div>
            <h1>{item.siteRef.replaceAll("_", " ").toLowerCase()}</h1>
            <p>
              {item.status.replaceAll("_", " ").toLowerCase()} · score version{" "}
              {item.scoreVersion} · snapshot {item.snapshotSha256?.slice(0, 12)}…
            </p>
          </div>
        </header>
        {latest ? (
          <section className="resource-panel" aria-labelledby="risk-score-title">
            <div className="resource-heading">
              <div>
                <h2 id="risk-score-title">Score breakdown</h2>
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
                      <td>{version.version}</td>
                      <td>{version.completeness}/20</td>
                      <td>{version.domain}/20</td>
                      <td>{version.category}/30</td>
                      <td>{version.pricing}/15</td>
                      <td>{version.claims}/15</td>
                      <td className="numeric">{version.totalScore}/100</td>
                      <td className={`severity severity-${version.severity.toLowerCase()}`}>{version.severity}</td>
                      <td>{version.confidence}</td>
                      <td className={version.hardStop ? "severity severity-critical" : undefined}>{version.hardStop ? "yes" : "no"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="supporting-copy">
              Review digest {latest.reviewSha256.slice(0, 24)}…
            </p>
          </section>
        ) : null}
        <section className="resource-panel" aria-labelledby="risk-findings-title">
          <div className="resource-heading">
            <div>
              <h2 id="risk-findings-title">Findings</h2>
              <p className="resource-note">Deterministic checks and cited model findings</p>
            </div>
            <span className="record-count">{item.findings.length} findings</span>
          </div>
          <div className="table-scroll" tabIndex={0} aria-label="Risk findings">
            <table className="operations-table">
              <thead>
                <tr>
                  <th scope="col">Source</th>
                  <th scope="col">Classification</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Confidence</th>
                  <th scope="col">Detail / quote</th>
                </tr>
              </thead>
              <tbody>
                {item.findings.map((finding) => (
                  <tr key={finding.id}>
                    <td>{finding.checkKey}</td>
                    <td>{finding.classification.replaceAll("_", " ").toLowerCase()}</td>
                    <td className={`severity severity-${finding.severity.toLowerCase()}`}>{finding.severity}</td>
                    <td>{finding.confidence}</td>
                    <td>{finding.quote ?? finding.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        {item.escalation ? (
          <section className="resource-panel" aria-labelledby="risk-escalation-title">
            <div className="resource-heading">
              <div>
                <h2 id="risk-escalation-title">Escalation</h2>
                <p className="resource-note">Hard stop or severity escalation</p>
              </div>
            </div>
            <p>
              {item.escalation.reason.replaceAll("_", " ").toLowerCase()} ·{" "}
              {item.escalation.status.replaceAll("_", " ").toLowerCase()}
              {item.escalation.disposition
                ? ` · ${item.escalation.disposition.replaceAll("_", " ").toLowerCase()}`
                : ""}
              {item.escalation.dispositionedAt ? (
                <>
                  {" "}· <Timestamp value={item.escalation.dispositionedAt} />
                </>
              ) : null}
            </p>
            {item.escalation.dispositionNote ? (
              <p>Disposition note: {item.escalation.dispositionNote}</p>
            ) : null}
          </section>
        ) : null}
        <RiskActions
          environmentId={environmentId}
          reviewId={item.id}
          csrfToken={session.csrfToken}
          permissions={permissionsFor(session.organisationRole)}
          escalationStatus={item.escalation?.status ?? null}
        />
      </main>
    </ConsoleShell>
  );
}
