"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { sendCommand } from "@/lib/console-command";

const EXAMPLES = [
  "Why is today's settlement lower than expected?",
  "Which payments are still unsettled?",
  "What is the refund cash impact today?",
  "When is the expected arrival tomorrow?",
];

export type AskAccount = { id: string; label: string; policy: string };

export function SettlementAsk({
  environmentId,
  csrfToken,
  accounts,
}: {
  environmentId: string;
  csrfToken: string;
  accounts: AskAccount[];
}) {
  const router = useRouter();
  const [accountId, setAccountId] = useState(accounts[0]?.id);
  const [question, setQuestion] = useState(EXAMPLES[0]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function ask(text: string) {
    setBusy(true);
    setMessage("");
    const result = await sendCommand<{ id: string }>(
      `/api/admin/v1/environments/${environmentId}/settlement-questions`,
      csrfToken,
      { question: text, merchantAccountId: accountId },
      { repeatable: true },
    );
    setBusy(false);
    if (!result.ok) {
      setMessage(result.message);
      return;
    }
    router.push(`/settlement/${result.value.id}?environment=${environmentId}`);
  }

  return (
    <section className="resource-panel" aria-labelledby="settlement-ask-title">
      <div className="resource-heading">
        <div>
          <h2 id="settlement-ask-title">Ask the settlement agent</h2>
          <p className="resource-note">Four supported intents</p>
        </div>
      </div>
      <div className="settlement-ask">
        {accounts.length > 0 ? (
          <>
            <label htmlFor="settlement-account">Merchant account</label>
            <select
              id="settlement-account"
              aria-describedby="settlement-policy"
              value={accountId}
              onChange={(event) => setAccountId(event.target.value)}
            >
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.label}
                </option>
              ))}
            </select>
            <p id="settlement-policy" className="resource-note">
              {accounts.find((account) => account.id === accountId)?.policy}
            </p>
          </>
        ) : (
          <p className="resource-note">
            The merchant accounts could not be read, so this asks about the default one.
          </p>
        )}
        <label htmlFor="settlement-question">Question</label>
        <textarea
          id="settlement-question"
          rows={2}
          maxLength={2000}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <div className="settlement-examples">
          {EXAMPLES.map((example) => (
            <button
              key={example}
              type="button"
              className="button button-secondary"
              disabled={busy}
              onClick={() => {
                setQuestion(example);
                void ask(example);
              }}
            >
              {example}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="button button-primary"
          disabled={busy || question.trim().length === 0}
          onClick={() => void ask(question)}
        >
          {busy ? "Answering…" : "Ask"}
        </button>
        {message ? (
          <p role="status" aria-live="polite">
            {message}
          </p>
        ) : null}
      </div>
    </section>
  );
}
