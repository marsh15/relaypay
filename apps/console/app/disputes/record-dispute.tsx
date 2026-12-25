"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { disputeReasons } from "@/components/casework/disputes";
import { tooLong } from "@/components/casework/limits";
import { withEnvironment } from "@/lib/console-redirect";
import { parseHundredths } from "@/lib/fees";
import { fieldLabel } from "@/lib/field-label";
import { formatRupees } from "@/lib/format-money";

/** What each kind of evidence can look like. */
const examples: Record<string, string> = {
  authenticationResult: "How the customer proved who they are, for example a 3-D Secure result.",
  customerCommunication: "What the customer wrote about this order.",
  deliveryStatus: "For example: delivered on 12 December.",
  deliveryProof: "For example the number of the signed delivery receipt.",
  invoice: "The invoice number and what it lists.",
  productDescription: "What the shop said about the product.",
  relatedPaymentId: "The other payment, if there is one, and what it paid for.",
  refundStatus: "For example: refunded in full on 12 December.",
};

/** Messages by field. `evidence` is about the evidence as a whole. */
type Problems = Record<string, string>;
type Refusal = { code: string; message: string; details?: Record<string, unknown> | null };
type Outcome = { id: string; created: boolean } | Refusal;

const unconfirmed: Refusal = {
  code: "",
  message:
    "RelayPay did not confirm this request, and it may have been recorded. Send it again unchanged: it cannot be recorded twice.",
};

/** Like sendCommand, but keeps the code and the details of a refusal, which name the field it is about. */
async function record(path: string, csrfToken: string, body: unknown): Promise<Outcome> {
  try {
    const response = await fetch(`/backend${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
      body: JSON.stringify(body),
    });
    const answer = (await response.json()) as { id: string; error?: Refusal };
    if (response.ok) return { id: answer.id, created: response.status === 201 };
    if (response.status === 401) {
      return {
        code: "",
        message: "Your session has ended, so nothing was recorded. Sign in again in another tab, then send this again.",
      };
    }
    return answer.error ?? unconfirmed;
  } catch {
    return unconfirmed;
  }
}

/** Puts a refusal at the field it is about. Empty when it is about none of them. */
function placed({ code, message, details }: Refusal): Problems {
  switch (code) {
    case "RESOURCE_NOT_FOUND":
      return { paymentIntentId: "This environment has no payment with this ID." };
    case "DISPUTE_REFERENCE_REUSED":
      return { networkDisputeId: `${message}. Check the reference, the payment, the reason and the amount.` };
    case "DISPUTE_AMOUNT_EXCEEDS_CAPTURED":
      return details?.capturedAmount
        ? { amount: `${message}. This payment captured ${formatRupees(Number(details.capturedAmount))}.` }
        : { paymentIntentId: "Nothing was captured on this payment, so there is nothing to dispute." };
    case "EVENT_CONTAINS_PII":
      return {
        evidence: "Take out what identifies a person: an e-mail address, a phone number or an account number.",
      };
    case "DISPUTE_EVIDENCE_NOT_ASKED":
      return { evidence: message };
    case "VALIDATION_ERROR": {
      const errors = (details?.errors ?? []) as Array<{ loc: Array<string | number>; msg: string }>;
      return Object.fromEntries(errors.map(({ loc, msg }) => [loc.at(-1), `${msg}.`]));
    }
    default:
      return {};
  }
}

/** What the page can tell without asking the API. `keptTime` is a passed time that was entered twice. */
function check(values: Record<string, string>, form: HTMLFormElement, keptTime: string): Problems {
  const found: Problems = {};
  if (!/^pay_[0-9a-f]{32}$/.test(values.paymentIntentId.trim())) {
    found.paymentIntentId = "A payment ID is pay_ followed by 32 letters and digits.";
  }
  if (!values.networkDisputeId.trim()) found.networkDisputeId = "Enter the reference the network gave.";
  if (!values.reasonCode) found.reasonCode = "Choose the reason the network gave.";
  if (!parseHundredths(values.amount)) found.amount = "Enter an amount above zero, with at most two decimals.";
  if (!values.dueAt || (form.elements.namedItem("dueAt") as HTMLInputElement).validity.badInput) {
    found.dueAt = "Enter a date and a time.";
  } else if (Date.parse(`${values.dueAt}Z`) < Date.now() && values.dueAt !== keptTime) {
    // It cannot be corrected later, and a late dispute is still worth recording.
    found.dueAt = "This time has passed. Correct it, or record the dispute once more to keep it.";
  }
  for (const field of disputeReasons[values.reasonCode]?.evidence ?? []) {
    const problem = tooLong((values[field] ?? "").trim(), 500);
    if (problem) found[field] = problem;
  }
  return found;
}

type Control = { id: string; name: string; "aria-invalid": boolean; "aria-describedby": string | undefined };

function Field({
  name,
  label,
  hint,
  problem,
  wide,
  children,
}: {
  name: string;
  label: string;
  hint?: string;
  problem: string | undefined;
  wide?: boolean;
  children: (control: Control) => ReactNode;
}) {
  const id = `dispute-${name}`;
  const described = [hint && `${id}-hint`, problem && `${id}-problem`].filter(Boolean).join(" ");
  return (
    <div className={wide ? "case-wide" : undefined}>
      <label htmlFor={id}>{label}</label>
      {children({ id, name, "aria-invalid": Boolean(problem), "aria-describedby": described || undefined })}
      {hint ? <p className="resource-note" id={`${id}-hint`}>{hint}</p> : null}
      {problem ? <p className="field-error" id={`${id}-problem`}>{problem}</p> : null}
    </div>
  );
}

const unset = { networkDisputeId: "", reasonCode: "", amount: "", dueAt: "" };

export function RecordDispute({
  environmentId,
  csrfToken,
  payment,
}: {
  environmentId: string;
  csrfToken: string;
  payment: string;
}) {
  const router = useRouter();
  const [values, setValues] = useState<Record<string, string>>({ ...unset, paymentIntentId: payment });
  const [problems, setProblems] = useState<Problems>({});
  const [keptTime, setKeptTime] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<ReactNode>("");
  const asked = disputeReasons[values.reasonCode]?.evidence ?? [];

  function change(event: { target: { name: string; value: string } }) {
    setValues({ ...values, [event.target.name]: event.target.value });
  }

  function show(found: Problems, form: HTMLFormElement, text: string) {
    flushSync(() => {
      setProblems(found);
      setMessage(text);
    });
    form.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const found = check(values, form, keptTime);
    setKeptTime(values.dueAt);
    show(found, form, "");
    if (Object.keys(found).length) return;
    setBusy(true);
    const outcome = await record(`/api/admin/v1/environments/${environmentId}/disputes`, csrfToken, {
      paymentIntentId: values.paymentIntentId.trim(),
      networkDisputeId: values.networkDisputeId.trim(),
      reasonCode: values.reasonCode,
      amount: parseHundredths(values.amount),
      dueAt: `${values.dueAt}Z`,
      evidence: Object.fromEntries(
        asked.map((field) => [field, (values[field] ?? "").trim()]).filter(([, text]) => text),
      ),
    });
    if ("code" in outcome) {
      setBusy(false);
      show(placed(outcome), form, "Nothing was recorded.");
      if (!form.querySelector('[aria-invalid="true"]')) setMessage(outcome.message);
      return;
    }
    const path = withEnvironment(`/disputes/${outcome.id}`, environmentId);
    if (outcome.created) {
      router.push(path);
      return;
    }
    setBusy(false);
    setMessage(
      <>This dispute was already recorded, and nothing was changed. <Link href={path}>Open the case</Link></>,
    );
  }

  return (
    <form className="fee-form case-form" noValidate onSubmit={(event) => void submit(event)}>
      <div className="field-grid">
        <Field
          wide
          name="paymentIntentId"
          label="Payment ID"
          hint="The payment the customer disputes."
          problem={problems.paymentIntentId}
        >
          {(control) => (
            <input {...control} type="text" autoComplete="off" spellCheck={false} value={values.paymentIntentId} onChange={change} />
          )}
        </Field>
        <Field name="networkDisputeId" label="Network reference" problem={problems.networkDisputeId}>
          {(control) => (
            <input {...control} type="text" autoComplete="off" spellCheck={false} value={values.networkDisputeId} onChange={change} />
          )}
        </Field>
        <Field name="reasonCode" label="Reason" problem={problems.reasonCode}>
          {(control) => (
            <select {...control} value={values.reasonCode} onChange={change}>
              <option value="">Choose a reason</option>
              {Object.entries(disputeReasons).map(([code, { label }]) => <option key={code} value={code}>{label}</option>)}
            </select>
          )}
        </Field>
        <Field name="amount" label="Disputed amount (₹)" problem={problems.amount}>
          {(control) => (
            <input {...control} type="text" inputMode="decimal" autoComplete="off" value={values.amount} onChange={change} />
          )}
        </Field>
        <Field name="dueAt" label="Answer by (UTC)" problem={problems.dueAt}>
          {(control) => <input {...control} type="datetime-local" value={values.dueAt} onChange={change} />}
        </Field>
      </div>
      {asked.length ? (
        <fieldset className="case-evidence" aria-describedby="dispute-evidence-hint">
          <legend>Evidence</legend>
          <p className="supporting-copy" id="dispute-evidence-hint">
            {disputeReasons[values.reasonCode].claim} Give what shows otherwise. All of it is optional, but what is
            missing weakens the reply and cannot be added later. It goes to the network, so leave out names, e-mail
            addresses and phone numbers.
          </p>
          <div className="field-grid">
            {asked.map((field) => (
              <Field
                key={field}
                wide
                name={field}
                label={`${fieldLabel(field)} (optional)`}
                hint={examples[field]}
                problem={problems[field] ?? (values[field]?.trim() ? problems.evidence : undefined)}
              >
                {(control) => <textarea {...control} rows={2} value={values[field] ?? ""} onChange={change} />}
              </Field>
            ))}
          </div>
        </fieldset>
      ) : null}
      <button className="button button-primary" type="submit" disabled={busy}>
        {busy ? "Recording…" : "Record dispute"}
      </button>
      <p role="status">{message}</p>
    </form>
  );
}
