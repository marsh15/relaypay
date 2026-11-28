"use client";

import { useState, type FormEvent } from "react";
import type { ApiError } from "@/lib/types";
import styles from "./reconcile.module.css";

type Finding = {
  exception: string;
  kind: string;
  reference: string;
  side: string;
  expected_paise: string | null;
  actual_paise: string | null;
  detail: string;
};

type RowCounts = { rows: number; skipped: number };

type Preview = {
  settlement: RowCounts;
  orders: RowCounts;
  counts: Record<string, number>;
  total: number;
  coverage: string[];
  findings: Finding[];
};

const maxFileBytes = 5 * 1024 * 1024;
const previewUrl = "/backend/api/admin/v1/reconcile/preview";

function Results({ result }: { result: Preview }) {
  const categories = Object.entries(result.counts).filter(([, count]) => count > 0);
  const rowCount = result.settlement.rows + result.orders.rows;
  const zeroFindings = result.coverage.length
    ? "No discrepancies in the checks that ran."
    : "No discrepancies found.";

  return (
    <section className="resource-panel" aria-labelledby="reconcile-results-title">
      <div className="resource-heading">
        <h2 id="reconcile-results-title">Reconciliation results</h2>
      </div>
      <div className={styles.content}>
        <ul className={styles.counts}>
          <li>
            Settlement rows compared <strong>{result.settlement.rows}</strong> ({result.settlement.skipped} skipped)
          </li>
          <li>
            Order rows compared <strong>{result.orders.rows}</strong> ({result.orders.skipped} skipped)
          </li>
        </ul>
        <p>
          {result.total === 0
            ? rowCount === 0 ? "No rows to compare." : zeroFindings
            : `${result.total} ${result.total === 1 ? "finding" : "findings"}`}
        </p>
        {categories.length > 0 ? (
          <ul className={styles.counts} aria-label="Findings by category">
            {categories.map(([kind, count]) => (
              <li key={kind}>
                {kind.replaceAll("_", " ").toLowerCase()} <strong>{count}</strong>
              </li>
            ))}
          </ul>
        ) : null}
        {result.coverage.length ? (
          <details>
            <summary>Coverage notes and skipped checks</summary>
            <ul>
              {result.coverage.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          </details>
        ) : null}
        {result.total > result.findings.length ? (
          <p>
            Showing the first {result.findings.length} findings. Use the seller reconciliation CLI for the complete report.
          </p>
        ) : null}
      </div>
      {result.findings.length ? (
        <div className="table-scroll" role="region" tabIndex={0} aria-label="Scrollable reconciliation findings">
          <table className={`operations-table ${styles.findings}`}>
            <caption className="sr-only">Reconciliation findings</caption>
            <thead>
              <tr>
                <th scope="col">Exception</th>
                <th scope="col">Reference</th>
                <th scope="col">Type</th>
                <th scope="col">Side</th>
                <th scope="col">Expected (paise)</th>
                <th scope="col">Actual (paise)</th>
                <th scope="col">Detail</th>
              </tr>
            </thead>
            <tbody>
              {result.findings.map((finding) => (
                <tr key={JSON.stringify([finding.exception, finding.kind, finding.reference, finding.side])}>
                  <th scope="row">{finding.exception}</th>
                  <td>{finding.reference}</td>
                  <td>{finding.kind}</td>
                  <td>{finding.side}</td>
                  <td>{finding.expected_paise ?? "—"}</td>
                  <td>{finding.actual_paise ?? "—"}</td>
                  <td>{finding.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}

export function ReconcileForm({ csrfToken }: { csrfToken: string }) {
  const [format, setFormat] = useState("generic");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Preview | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    const files = new FormData(event.currentTarget);
    if (format === "mapping") files.delete("format");
    const fileBytes = Array.from(files.values()).reduce(
      (total, value) => total + (typeof value === "string" ? 0 : value.size),
      0,
    );
    if (fileBytes > maxFileBytes) {
      setError("Choose files that total 5 MiB or less.");
      return;
    }

    setPending(true);
    try {
      const response = await fetch(previewUrl, {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken },
        body: files,
      });
      if (!response.ok) {
        const payload = (await response.json().catch(() => null)) as ApiError | null;
        setError(payload?.error?.message ?? "The reconciliation could not be completed. Try again.");
        return;
      }
      setResult((await response.json()) as Preview);
    } catch {
      setError("The console could not reach the reconciliation service. Try again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className={styles.panels}>
      <section className="resource-panel" aria-labelledby="reconcile-upload-title">
        <div className="resource-heading">
          <h2 id="reconcile-upload-title">Upload CSVs</h2>
        </div>
        <div className={styles.content}>
          <p id="reconcile-limits">
            Use synthetic data only. Upload UTF-8 CSVs with headers, up to 50,000 data rows per CSV and 5 MiB across all files.
          </p>
          <form
            method="post"
            encType="multipart/form-data"
            onSubmit={submit}
            onChange={() => {
              setError(null);
              setResult(null);
            }}
            aria-describedby="reconcile-limits"
          >
            <fieldset className={styles.inputs} disabled={pending}>
              <legend className="sr-only">Reconciliation files</legend>
              <label htmlFor="reconcile-settlement">Settlement CSV</label>
              <input id="reconcile-settlement" name="settlement" type="file" accept=".csv,text/csv" required />
              <label htmlFor="reconcile-orders">Orders CSV</label>
              <input id="reconcile-orders" name="orders" type="file" accept=".csv,text/csv" required />
              <label htmlFor="reconcile-format">Settlement format</label>
              <select
                id="reconcile-format"
                name="format"
                value={format}
                onChange={(event) => setFormat(event.target.value)}
              >
                <option value="generic">Generic</option>
                <option value="razorpay">Razorpay sample</option>
                <option value="cashfree">Cashfree sample</option>
                <option value="mapping">Custom mapping</option>
              </select>
              {format === "mapping" ? (
                <>
                  <label htmlFor="reconcile-mapping">Mapping JSON</label>
                  <input id="reconcile-mapping" name="mapping" type="file" accept=".json,application/json" required />
                </>
              ) : null}
              <button className="button button-primary" type="submit">
                {pending ? "Comparing…" : "Compare files"}
              </button>
            </fieldset>
          </form>
          {error ? <p className="form-error" role="alert">{error}</p> : null}
          <p className="sr-only" role="status">
            {pending ? "Comparing files." : result ? "Comparison complete. Reconciliation results follow." : ""}
          </p>
        </div>
      </section>
      {result ? <Results result={result} /> : null}
    </div>
  );
}
