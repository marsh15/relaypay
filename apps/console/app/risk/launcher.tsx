"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";
import { needsRole } from "@/lib/permissions";

const SITES = [
  "COMPLETE_CLEAN",
  "MISSING_POLICIES",
  "YOUNG_DOMAIN",
  "PRICE_OUTLIER",
  "SUSPICIOUS_CLAIMS",
  "PROHIBITED_CATEGORY",
];

export function RiskReviewLauncher({
  environmentId,
  csrfToken,
  permitted,
}: {
  environmentId: string;
  csrfToken: string;
  permitted: boolean;
}) {
  const router = useRouter();
  const [siteRef, setSiteRef] = useState(SITES[0]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function start() {
    setBusy(true);
    setMessage("");
    const result = await sendCommand<{ id: string }>(
      `/api/admin/v1/environments/${environmentId}/risk-reviews`,
      csrfToken,
      { siteRef },
    );
    setBusy(false);
    if (!result.ok) {
      setMessage(result.message);
      return;
    }
    router.push(`/risk/${result.value.id}?environment=${environmentId}`);
  }

  return (
    <section className="resource-panel" aria-labelledby="risk-launcher-title">
      <div className="resource-heading">
        <div>
          <h2 id="risk-launcher-title">Start a review</h2>
          <p className="resource-note">Synthetic sites only</p>
        </div>
      </div>
      <div className="settlement-ask">
        <label htmlFor="risk-site">Merchant site snapshot</label>
        <select
          id="risk-site"
          value={siteRef}
          onChange={(event) => setSiteRef(event.target.value as (typeof SITES)[number])}
        >
          {SITES.map((site) => (
            <option key={site} value={site}>
              {site.replaceAll("_", " ").toLowerCase()}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="button button-primary"
          disabled={busy || !permitted}
          onClick={() => void start()}
        >
          {busy ? "Reviewing…" : "Run risk review"}
        </button>
        {permitted ? null : <p className="supporting-copy">Running a review {needsRole.operate}</p>}
        {message ? (
          <p role="status" aria-live="polite">
            {message}
          </p>
        ) : null}
      </div>
    </section>
  );
}
