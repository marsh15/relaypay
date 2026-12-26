import Link from "next/link";
import type { ReactNode } from "react";
import { FeeLimits, FeeRate } from "@/components/evidence/fee-terms";
import { ReplayDeliveryButton } from "@/components/evidence/replay-delivery-button";
import { SafeJson } from "@/components/evidence/safe-json";
import { Digest, Money, StateBadge, Timestamp } from "@/components/evidence/shared";
import { SubjectLink, type Subject } from "@/components/subject-link";
import { fieldLabel } from "@/lib/field-label";
import { formatPercent, type FeeTerms } from "@/lib/fees";
import { reviewReason } from "@/lib/review-reasons";
import { contradiction, evidencePath } from "@/lib/contradictions";
import type { Contradiction, Payout, ProviderOperation } from "@/lib/types";
import { RetryPayout, RevokeKey } from "./row-actions";

/** What a cell needs besides its own row. */
export type Scope = {
  environmentId: string;
  href: (path: string) => string;
  accountName: (id: string | null) => string;
  /** Null for a role that may not move money or change keys. */
  csrfToken: string | null;
};
type Column<Row> = [label: string, cell: (row: Row, scope: Scope) => ReactNode, align?: "numeric" | "count"];
type Filters = {
  statuses?: readonly string[];
  byAccount?: boolean;
  /** What a person can do about these records that this page does not offer. */
  note?: ReactNode;
};
type Recorded = { id: string; createdAt: string };
type Delivery = Recorded & Subject & {
  eventType: string;
  status: string;
  lastErrorCode: string | null;
  attemptCount: number;
  replayStatus: string | null;
};

/** The columns an operator needs from one resource, and the filters its API route accepts. */
function resource<Row extends Recorded>(label: string, columns: Column<Row>[], filters: Filters = {}) {
  function Records({ rows, scope }: { rows: unknown[]; scope: Scope }) {
    return (
      <div className="table-scroll" tabIndex={0} aria-label="Scrollable operational records">
        <table className="operations-table">
          <thead>
            <tr>
              {columns.map(([name, , align]) => (
                <th scope="col" key={name} className={align}>{name}</th>
              ))}
              <th scope="col">Raw</th>
            </tr>
          </thead>
          <tbody>
            {(rows as Row[]).map((row) => (
              <tr key={row.id}>
                {columns.map(([name, cell, align], index) =>
                  index === 0 ? (
                    <th scope="row" key={name}>{cell(row, scope)}</th>
                  ) : (
                    <td key={name} className={align}>{cell(row, scope)}</td>
                  ),
                )}
                <td><SafeJson value={row} label="JSON" /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return { label, Records, ...filters };
}

function Named({ children, id }: { children: ReactNode; id: string }) {
  return (
    <>
      {children}
      <div><code>{id}</code></div>
    </>
  );
}

function AccountLink({ id, scope }: { id: string; scope: Scope }) {
  return <Link href={scope.href(`/balances/${id}`)}>{scope.accountName(id)}</Link>;
}

/** Why something waits for review, or the code it failed with. */
function StatusCell({ status, reason, failure }: { status: string; reason?: string | null; failure?: string | null }) {
  return (
    <>
      <StateBadge state={status} />
      {status === "REQUIRES_REVIEW" ? <div>{reviewReason(reason).label}</div> : null}
      {failure ? <div><code>{failure}</code></div> : null}
    </>
  );
}

function Time({ value }: { value: string | null }) {
  return value ? <Timestamp value={value} /> : "—";
}

const settling = ["PROCESSING", "REQUIRES_REVIEW", "SUCCEEDED", "FAILED"] as const;

export const resources = {
  "merchant-accounts": resource<Recorded & { name: string; reference: string; status: string; isDefault: boolean }>(
    "Merchant accounts",
    [
      ["Merchant account", (row, scope) => (
        <Named id={row.id}><Link href={scope.href(`/balances/${row.id}`)}>{row.name}</Link></Named>
      )],
      ["Reference", (row) => <code>{row.reference}</code>],
      ["Status", (row) => <StateBadge state={row.status} />],
      ["Default", (row) => (row.isDefault ? "Yes" : "No")],
      ["Created", (row) => <Timestamp value={row.createdAt} />],
    ],
  ),
  "fee-schedules": resource<
    Recorded & FeeTerms & { merchantAccountId: string; version: number; status: string; effectiveFrom: string }
  >(
    "Fee schedules",
    [
      ["Merchant account", (row, scope) => <AccountLink id={row.merchantAccountId} scope={scope} />],
      ["Version", (row) => row.version, "count"],
      ["Status", (row) => <StateBadge state={row.status} />],
      ["Applies from", (row) => <Timestamp value={row.effectiveFrom} />],
      ["Fee", (row) => <FeeRate terms={row} />],
      ["Fee limits", (row) => <FeeLimits terms={row} />],
      ["GST on fee", (row) => formatPercent(row.gstBps)],
    ],
    { statuses: ["IN_EFFECT", "SCHEDULED", "REPLACED"], byAccount: true },
  ),
  settlements: resource<
    Recorded & { merchantAccountId: string; status: string; settledAmount: number; completedAt: string | null }
  >(
    "Settlements",
    [
      ["Settlement", (row) => <code>{row.id}</code>],
      ["Merchant account", (row, scope) => <AccountLink id={row.merchantAccountId} scope={scope} />],
      ["Status", (row) => <StateBadge state={row.status} />],
      ["Completed", (row) => <Time value={row.completedAt} />],
      ["Settled", (row) => <Money paise={row.settledAmount} />, "numeric"],
    ],
    { byAccount: true },
  ),
  beneficiaries: resource<
    Recorded & { displayName: string; reference: string; bankAccountReference: string; status: string }
  >(
    "Beneficiaries",
    [
      ["Beneficiary", (row) => <Named id={row.id}>{row.displayName}</Named>],
      ["Reference", (row) => <code>{row.reference}</code>],
      ["Bank account", (row) => row.bankAccountReference],
      ["Status", (row) => <StateBadge state={row.status} />],
      ["Created", (row) => <Timestamp value={row.createdAt} />],
    ],
    { note: <>An administrator adds one through the API: <code>POST /beneficiaries</code>.</> },
  ),
  payouts: resource<Payout>(
    "Payouts",
    [
      ["Payout", (row) => <Named id={row.id}>To {row.beneficiaryName}</Named>],
      ["Status", (row, scope) => (
        <>
          <StatusCell status={row.status} reason={row.reviewReason} failure={row.failureCode} />
          {scope.csrfToken ? (
            <RetryPayout
              path={`/api/admin/v1/environments/${scope.environmentId}/payouts/${row.id}/attempts`}
              csrfToken={scope.csrfToken}
              amount={row.amount}
              beneficiary={row.beneficiaryName}
              status={row.status}
              failureCode={row.failureCode}
            />
          ) : null}
        </>
      )],
      ["Amount", (row) => <Money paise={row.amount} />, "numeric"],
      ["Merchant account", (row, scope) => <AccountLink id={row.merchantAccountId} scope={scope} />],
      ["Attempt", (row) => row.attemptNumber, "count"],
      ["Created", (row) => <Timestamp value={row.createdAt} />],
    ],
    {
      statuses: settling,
      byAccount: true,
      note: (
        <>
          An administrator pays out an account&apos;s eligible balance through the API: <code>POST /payouts</code>. A
          failed payout can be retried here.
        </>
      ),
    },
  ),
  "provider-operations": resource<ProviderOperation>(
    "Provider operations",
    [
      ["Operation", (row) => <Named id={row.id}>{row.kind}</Named>],
      ["Status", (row) => <StatusCell status={row.status} reason={row.reviewReason} />],
      ["Amount", (row) => <Money paise={row.amount} />, "numeric"],
      ["Payment", (row, scope) => (
        <Link href={scope.href(`/payments/${row.paymentIntentId}`)}><code>{row.paymentIntentId}</code></Link>
      )],
      ["Attempts", (row) => row.attemptCount, "count"],
      ["Sent", (row) => <Time value={row.lastSentAt} />],
    ],
    { statuses: settling },
  ),
  contradictions: resource<Contradiction>("Contradicted results", [
    ["Status", (row) => (
      <>
        <StateBadge state={row.status} />
        {row.resolvedAt ? <div>{row.resolvedBy}, <Timestamp value={row.resolvedAt} /></div> : null}
      </>
    )],
    ["What later evidence says", (row) => contradiction(row).label],
    ["Record", (row, scope) => {
      const path = evidencePath(row);
      const id = <code>{row.targetId}</code>;
      return path ? <Link href={scope.href(path)}>{id}</Link> : id;
    }],
    ["Recorded as", (row) => (row.details.recordedStatus ? <StateBadge state={row.details.recordedStatus} /> : "—")],
    ["Found", (row) => <Timestamp value={row.createdAt} />],
    ["What was done", (row) => row.resolutionNote ?? "—"],
  ], { statuses: ["OPEN", "RESOLVED"] }),
  connectors: resource<
    Recorded & { reference: string; kind: string; status: string; circuitState: string; consecutiveFailures: number }
  >("Connectors", [
    ["Connector", (row) => <Named id={row.id}>{row.reference}</Named>],
    ["Kind", (row) => row.kind.replaceAll("_", " ")],
    ["Status", (row) => <StateBadge state={row.status} />],
    ["Circuit", (row) => row.circuitState.replaceAll("_", " ")],
    ["Failures in a row", (row) => row.consecutiveFailures, "count"],
    ["Created", (row) => <Timestamp value={row.createdAt} />],
  ], { note: <>An administrator adds and activates one through the API: <code>POST /connector-versions</code>.</> }),
  "inbound-webhooks": resource<
    Recorded & { providerEventId: string; status: string; attemptCount: number; payloadSha256: string }
  >("Inbound webhooks", [
    ["Provider event", (row) => <Named id={row.id}><code>{row.providerEventId}</code></Named>],
    ["Status", (row) => <StateBadge state={row.status} />],
    ["Attempts", (row) => row.attemptCount, "count"],
    ["Payload digest", (row) => <Digest value={row.payloadSha256} />],
    ["Received", (row) => <Timestamp value={row.createdAt} />],
  ]),
  "outbound-webhooks": resource<Delivery & { nextAttemptAt: string | null; deliveredAt: string | null }>("Outbound webhooks", [
    ["Event", (row) => <Named id={row.id}>{row.eventType}</Named>],
    ["For", (row, scope) => <SubjectLink subject={row} environmentId={scope.environmentId} />],
    ["Status", (row) => <StatusCell status={row.status} failure={row.lastErrorCode} />],
    ["Attempts", (row) => row.attemptCount, "count"],
    ["Created", (row) => <Timestamp value={row.createdAt} />],
    ["Delivered", (row) => <Time value={row.deliveredAt} />],
    // The API keeps the last planned attempt on a finished delivery, where it means nothing.
    ["Next attempt", (row) => (
      <Time value={["DELIVERED", "DEAD_LETTER"].includes(row.status) ? null : row.nextAttemptAt} />
    )],
  ]),
  "dead-letters": resource<Delivery & { deadLetteredAt: string | null }>(
    "Dead letters",
    [
      ["Event", (row) => <Named id={row.id}>{row.eventType}</Named>],
      ["For", (row, scope) => <SubjectLink subject={row} environmentId={scope.environmentId} />],
      ["Why", (row) => <code>{row.lastErrorCode ?? "—"}</code>],
      ["Replay", (row, scope) => (
        <>
          {row.replayStatus ? <StateBadge state={row.replayStatus} /> : "Not replayed"}
          {scope.csrfToken ? (
            <ReplayDeliveryButton
              deliveryId={row.id}
              eventType={row.eventType}
              status={row.status}
              csrfToken={scope.csrfToken}
            />
          ) : null}
        </>
      )],
      ["Attempts", (row) => row.attemptCount, "count"],
      ["Given up", (row) => <Time value={row.deadLetteredAt} />],
    ],
    { note: "The merchant never received these. Fix what refused them, then an administrator can replay each one." },
  ),
  reconciliation: resource<
    Recorded & { type: string; status: string; acknowledgementNote: string | null; resolutionNote: string | null }
  >("Reconciliation", [
    ["Mismatch", (row, scope) => (
      <Link href={scope.href(`/mismatches/${row.id}`)}><code>{row.id}</code></Link>
    )],
    ["Type", (row) => row.type.replaceAll("_", " ")],
    ["Status", (row) => <StateBadge state={row.status} />],
    ["Latest note", (row) => row.resolutionNote ?? row.acknowledgementNote ?? "—"],
    ["Found", (row) => <Timestamp value={row.createdAt} />],
  ]),
  "api-keys": resource<
    Recorded & {
      name: string;
      status: string;
      scopes: string[];
      revokedAt: string | null;
      versions: Array<{ version: number; prefix: string; status: string; lastUsedAt: string | null }>;
      rateLimitRps: number | null;
      rateLimitBurst: number | null;
    }
  >("API keys", [
    ["Key", (row) => <Named id={row.id}>{row.name}</Named>],
    ["Status", (row, scope) => (
      <>
        <StateBadge state={row.status} />
        {row.revokedAt ? <div><Timestamp value={row.revokedAt} /></div> : null}
        {scope.csrfToken ? (
          <RevokeKey
            path={`/api/admin/v1/environments/${scope.environmentId}/api-keys/${row.id}/revoke`}
            csrfToken={scope.csrfToken}
            name={row.name}
            status={row.status}
          />
        ) : null}
      </>
    )],
    ["Versions by prefix", (row) => (
      <ul className="cell-list">
        {row.versions.map((version) => (
          <li key={version.version}>
            <code>{version.prefix}</code> <StateBadge state={version.status} />
            <div>
              Version {version.version},{" "}
              {version.lastUsedAt ? <>last used <Timestamp value={version.lastUsedAt} /></> : "never used"}
            </div>
          </li>
        ))}
      </ul>
    )],
    ["Scopes", (row) => (
      <ul className="cell-list">{row.scopes.map((scope) => <li key={scope}><code>{scope}</code></li>)}</ul>
    )],
    ["Rate limit", (row) =>
      row.rateLimitRps === null ? "Default" : `${row.rateLimitRps} a second, burst ${row.rateLimitBurst ?? "default"}`],
  ], {
    note: (
      <>
        For a leaked key, find its prefix below and revoke it. An administrator creates and rotates keys through the API:{" "}
        <code>POST /api-keys</code>, <code>POST /api-keys/{"{id}"}/rotate</code>.
      </>
    ),
  }),
  "audit-logs": resource<
    Recorded & {
      scope: "ORGANISATION" | "ENVIRONMENT";
      actorType: string;
      actorName: string | null;
      action: string;
      targetType: string;
      targetId: string;
      details: Record<string, unknown>;
    }
  >("Audit logs", [
    ["Action", (row) => (
      <>
        {row.action.replaceAll("_", " ")}
        {row.scope === "ORGANISATION" ? <div>Whole organisation</div> : null}
      </>
    )],
    ["By", (row) => row.actorName ?? row.actorType.replaceAll("_", " ").toLowerCase()],
    ["Recorded", (row) => <Timestamp value={row.createdAt} />],
    ["Target", (row) => <Named id={row.targetId}>{row.targetType.replaceAll("_", " ")}</Named>],
    ["Details", (row) => (
      <ul className="cell-list cell-details">
        {Object.entries(row.details).map(([field, value]) => (
          <li key={field}>
            {fieldLabel(field)}:{" "}
            {typeof value === "number" && /amount$/i.test(field) ? (
              <Money paise={value} />
            ) : typeof value === "object" ? (
              JSON.stringify(value)
            ) : (
              String(value)
            )}
          </li>
        ))}
      </ul>
    )],
  ]),
  "operational-metrics": resource<
    Recorded & { method: string; route: string; statusCode: number; durationMs: number }
  >("Operational metrics", [
    ["Request", (row) => <><code>{row.method} {row.route}</code></>],
    ["Status", (row) => row.statusCode, "count"],
    ["Duration", (row) => `${row.durationMs.toLocaleString("en-IN")} ms`, "count"],
    ["Received", (row) => <Timestamp value={row.createdAt} />],
  ]),
};

export type ResourceKey = keyof typeof resources;
