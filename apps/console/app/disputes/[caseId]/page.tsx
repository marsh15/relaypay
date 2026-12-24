import type { Metadata } from "next";
import { ConsoleShell } from "@/components/console-shell";
import { SafeJson } from "@/components/evidence/safe-json";
import { Timestamp } from "@/components/evidence/shared";
import { consoleLoginPath, type QueryValue } from "@/lib/console-redirect";
import { permissionsFor } from "@/lib/permissions";
import { readRecord, requireEnvironmentId, requireSession } from "@/lib/server-reads";
import { DisputeActions } from "./dispute-actions";

export const metadata: Metadata = { title: "Dispute case" };
type Draft = { id:string; version:number; authorType:string; classification:string; confidence:string; responseText:string; selectedEvidence:Array<{recordType:string;recordId:string;fieldPaths:string[];snapshotSha256:string}>; missingEvidence:string[]; sha256:string };
type Package = { id:string; version:number; status:string; sha256:string; byteLength:number; approvalRequestId:string|null; approvalStatus:string|null; makerIsCurrentUser?:boolean };
type Case = { id:string; networkDisputeId:string; reasonCode:string; amount:number; currency:string; status:string; dueAt:string; sourceSha256:string; drafts:Draft[]; packages:Package[] };

export default async function DisputeCasePage({params,searchParams}:{params:Promise<{caseId:string}>;searchParams:Promise<{environment?: QueryValue}>}) {
  const [{ caseId }, query] = await Promise.all([params, searchParams]);
  const path = `/disputes/${encodeURIComponent(caseId)}`;
  const session = await requireSession(path, query.environment);
  const environmentId = requireEnvironmentId(query.environment);
  const item = await readRecord<Case>(
    `/api/admin/v1/environments/${environmentId}/disputes/${encodeURIComponent(caseId)}`,
    consoleLoginPath(path, environmentId),
  );
  const latestDraft=item.drafts[0]??null; const latestPackage=item.packages[0]??null;
  return <ConsoleShell session={session}><main id="main-content" className="page page-operations"><header className="operations-header"><div><h1>{item.networkDisputeId}</h1><p>{item.reasonCode.replaceAll("_"," ")} · {item.currency} {(item.amount/100).toFixed(2)} · {item.status.replaceAll("_"," ")} · due <Timestamp value={item.dueAt}/></p></div></header>
    <DisputeActions environmentId={environmentId} caseId={item.id} caseStatus={item.status} csrfToken={session.csrfToken} permissions={permissionsFor(session.organisationRole)} latestDraft={latestDraft} latestPackage={latestPackage}/>
    <section className="resource-panel"><div className="resource-heading"><div><h2>Latest draft</h2><p className="resource-note">Explicit selected and missing evidence</p></div></div>{latestDraft ? <SafeJson value={latestDraft}/> : <div className="resource-empty" role="status"><h3>No draft yet</h3><p>Generate a deterministic draft from allowlisted evidence.</p></div>}</section>
    <section className="resource-panel"><div className="resource-heading"><div><h2>Packages</h2></div></div><SafeJson value={{sourceSha256:item.sourceSha256,packages:item.packages}}/></section>
  </main></ConsoleShell>;
}
