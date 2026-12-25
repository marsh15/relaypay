"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { merchantSites } from "@/components/casework/risk";
import { withEnvironment } from "@/lib/console-redirect";
import { sendCommand } from "@/lib/console-command";

export function RiskReviewLauncher({ environmentId, csrfToken }: { environmentId: string; csrfToken: string }) {
  const router = useRouter();
  const [siteRef, setSiteRef] = useState("COMPLETE_CLEAN");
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
    if (result.ok) router.push(withEnvironment(`/risk/${result.value.id}`, environmentId));
    else setMessage(result.message);
  }

  return (
    <div className="settlement-ask">
      <label htmlFor="risk-site">Merchant site snapshot</label>
      <select id="risk-site" value={siteRef} onChange={(event) => setSiteRef(event.target.value)}>
        {Object.entries(merchantSites).map(([code, name]) => <option key={code} value={code}>{name}</option>)}
      </select>
      <button type="button" className="button button-primary" disabled={busy} onClick={() => void start()}>
        {busy ? "Reviewing…" : "Run risk review"}
      </button>
      <p role="status">{message}</p>
    </div>
  );
}
