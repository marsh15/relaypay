"use client";

import { useState } from "react";
import { Money } from "@/components/evidence/shared";
import { captureFee, parseHundredths, type FeeTerms } from "@/lib/fees";

/** Above ten crore rupees the fee could no longer be computed exactly in the browser. */
const mostPaise = 10_000_000_000;

/** What each set of terms leaves the merchant; terms are null while the form cannot be read. */
export function FeePreview({ versions }: { versions: Array<{ label: string; terms: FeeTerms | null }> }) {
  const [text, setText] = useState("1000.00");
  const parsed = parseHundredths(text);
  const amount = parsed && parsed <= mostPaise ? parsed : null;
  return (
    <>
      <div className="field-grid">
        <div>
          <label htmlFor="fee-example">Example capture (₹)</label>
          <input
            id="fee-example"
            inputMode="decimal"
            autoComplete="off"
            value={text}
            aria-invalid={amount === null}
            aria-describedby={amount === null ? "fee-example-error" : undefined}
            onChange={(event) => setText(event.target.value)}
          />
          {amount === null ? (
            <p className="field-error" id="fee-example-error">Enter more than 0 and at most ₹10,00,00,000.</p>
          ) : null}
        </div>
      </div>
      <div className="table-scroll table-narrow" tabIndex={0} aria-label="Fee on the example capture">
        <table className="operations-table">
          <thead>
            <tr>
              <th scope="col">On this capture</th>
              <th scope="col" className="numeric">Fee</th>
              <th scope="col" className="numeric">GST</th>
              <th scope="col" className="numeric">Merchant gets</th>
            </tr>
          </thead>
          <tbody>
            {versions.map(({ label, terms }) => {
              const split = terms && amount ? captureFee(amount, terms) : null;
              return (
                <tr key={label}>
                  <th scope="row">{label}</th>
                  <td className="numeric">{split ? <Money paise={split.fee} /> : "—"}</td>
                  <td className="numeric">{split ? <Money paise={split.gst} /> : "—"}</td>
                  <td className="numeric">
                    {split ? split.net < 0 ? "Capture refused" : <Money paise={split.net} /> : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
