import Link from "next/link";
import { Money, Timestamp } from "@/components/evidence/shared";
import { SubjectLink, type Subject } from "@/components/subject-link";
import { withEnvironment } from "@/lib/console-redirect";

export type BalanceEntry = {
  id: string;
  journalId: string;
  type: string;
  pendingDelta: number;
  availableDelta: number;
  receivableDelta: number;
  payoutClearingDelta: number;
  createdAt: string;
} & Subject;

/** The API returns at most this many, newest first. */
const entryLimit = 500;
const shownEntries = 25;

function Delta({ paise }: { paise: number }) {
  return (
    <td className="numeric">
      {paise === 0 ? "—" : <>{paise > 0 ? "+" : ""}<Money paise={paise} /></>}
    </td>
  );
}

export function BalanceEntries({
  entries,
  environmentId,
  showAll,
  allHref,
}: {
  entries: BalanceEntry[] | null;
  environmentId: string;
  showAll: boolean;
  allHref: string;
}) {
  const shown = entries?.slice(0, showAll ? entryLimit : shownEntries) ?? [];
  return (
    <section className="resource-panel" aria-labelledby="entries-title">
      <div className="resource-heading">
        <div>
          <h2 id="entries-title">Balance entries</h2>
          <p className="resource-note">What each posted journal changed, newest first</p>
        </div>
        {entries?.length ? (
          <span className="record-count">
            {shown.length < entries.length ? `${shown.length} of ` : ""}
            {entries.length >= entryLimit ? `latest ${entries.length}` : entries.length}{" "}
            {entries.length === 1 ? "entry" : "entries"}
          </span>
        ) : null}
      </div>
      {entries === null ? (
        <div className="callout callout-danger" role="alert">Balance entries are temporarily unavailable.</div>
      ) : null}
      {entries?.length === 0 ? (
        <div className="resource-empty" role="status">
          <h3>No balance entries</h3>
          <p>The first capture on this account posts the first one.</p>
        </div>
      ) : null}
      {shown.length ? (
        <div className="table-scroll" tabIndex={0} aria-label="Scrollable balance entries table">
          <table className="operations-table">
            <thead>
              <tr>
                <th scope="col">Entry</th>
                <th scope="col" className="numeric">Pending</th>
                <th scope="col" className="numeric">Available</th>
                <th scope="col" className="numeric">Receivable</th>
                <th scope="col" className="numeric">Payout clearing</th>
                <th scope="col">For</th>
                <th scope="col">Journal</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((entry) => (
                <tr key={entry.id}>
                  <th scope="row">
                    {entry.type.replaceAll("_", " ")}
                    <div><Timestamp value={entry.createdAt} /></div>
                  </th>
                  <Delta paise={entry.pendingDelta} />
                  <Delta paise={entry.availableDelta} />
                  <Delta paise={entry.receivableDelta} />
                  <Delta paise={entry.payoutClearingDelta} />
                  <td><SubjectLink subject={entry} environmentId={environmentId} /></td>
                  <td>
                    <Link href={withEnvironment(`/ledger/${entry.journalId}`, environmentId)}>
                      <code>{entry.journalId}</code>
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {entries && shown.length < entries.length ? (
        <p className="supporting-copy"><Link href={allHref}>Show all {entries.length} entries</Link></p>
      ) : null}
    </section>
  );
}
