"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useScopedPath } from "./scoped-link";

const routes: Array<[RegExp, (id: string) => string]> = [
  [/^pay_[0-9a-f]{32}$/, (id) => `/payments/${id}`],
  [/^jrn_[0-9a-f]{32}$/, (id) => `/ledger/${id}`],
];

export function RecordJump() {
  const router = useRouter();
  const scoped = useScopedPath();
  const [error, setError] = useState<string | null>(null);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = String(new FormData(event.currentTarget).get("record") ?? "").trim();
    const route = routes.find(([pattern]) => pattern.test(id));
    if (!route) {
      setError("Paste a pay_ or jrn_ identifier.");
      return;
    }
    setError(null);
    event.currentTarget.reset();
    router.push(scoped(route[1](id)));
  }

  return (
    <form className="record-jump" onSubmit={submit} role="search" aria-label="Open record by ID">
      <label htmlFor="record-jump">Open record by ID</label>
      <div className="record-jump-row">
        <input
          id="record-jump"
          name="record"
          type="text"
          placeholder="pay_… or jrn_…"
          autoComplete="off"
          spellCheck={false}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "record-jump-error" : undefined}
          onChange={() => setError(null)}
        />
        <button className="button button-binding" type="submit">
          Open
        </button>
      </div>
      {error ? (
        <p id="record-jump-error" className="record-jump-error" role="alert">
          {error}
        </p>
      ) : null}
    </form>
  );
}
