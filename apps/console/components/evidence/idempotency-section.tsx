import type { Evidence } from "@/lib/evidence-types";
import { CheckMark, EvidenceSection } from "./shared";

export function IdempotencySection({ evidence }: { evidence: Evidence }) {
  const captureRecords = evidence.idempotency.filter(
    (item) => item.fingerprintSummary.route_template === "/payment_intents/{payment_intent_id}/capture",
  );
  const terminalDigests = captureRecords.flatMap((item) =>
    item.isTerminal && item.responseSha256 ? [item.responseSha256] : [],
  );
  const comparable = captureRecords.length >= 2 && terminalDigests.length === captureRecords.length;
  const identical = comparable && new Set(terminalDigests).size === 1;
  return (
    <EvidenceSection
      id="idempotency"
      title="Idempotency attachments"
      intro="Redacted key hints and route-aware fingerprints bound to canonical terminal bytes."
    >
      <div className={`invariant-banner ${identical ? "" : "invariant-query"}`}>
        <CheckMark ok={identical} />
        <strong>
          {comparable
            ? `Capture terminal response digests are ${identical ? "byte-identical" : "different"}.`
            : "Digest comparison requires two or more terminal capture keys."}
        </strong>
        {identical ? <code>{terminalDigests[0]}</code> : null}
      </div>
      <div className="table-scroll" tabIndex={0} aria-label="Scrollable idempotency evidence table">
        <table>
          <caption>Bound idempotency records, limited to {evidence.limits.perCollection}</caption>
          <thead>
            <tr>
              <th scope="col">Key hint</th>
              <th scope="col">Route</th>
              <th scope="col">Terminal</th>
              <th scope="col">Response digest</th>
            </tr>
          </thead>
          <tbody>
            {evidence.idempotency.map((item, index) => (
              <tr key={`${item.keyHint}-${index}`}>
                <td>
                  <code>{item.keyHint ?? "redacted"}</code>
                </td>
                <td>
                  <code>{String(item.fingerprintSummary.route_template ?? "unknown")}</code>
                </td>
                <td>{item.isTerminal ? "Yes" : "No"}</td>
                <td>
                  <code>{item.responseSha256 ?? "Pending"}</code>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </EvidenceSection>
  );
}
