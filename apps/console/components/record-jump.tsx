"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

export function RecordJump() {
  const router = useRouter();
  const environment = useSearchParams().get("environment");
  const [error, setError] = useState<string | null>(null);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const record = String(new FormData(event.currentTarget).get("record") ?? "").trim();
    if (!record) {
      setError("Paste an ID or a merchant reference.");
      return;
    }
    setError(null);
    event.currentTarget.reset();
    // The server knows which page holds a record; see app/open/page.tsx.
    router.push(`/open?${new URLSearchParams({ ...(environment ? { environment } : {}), record })}`);
  }

  return (
    <form className="record-jump" onSubmit={submit} role="search" aria-label="Find a record">
      <label htmlFor="record-jump">Find a record</label>
      <div className="record-jump-row">
        <input
          id="record-jump"
          name="record"
          type="text"
          placeholder="ID or reference"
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
