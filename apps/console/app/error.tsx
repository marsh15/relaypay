"use client";

export default function GlobalError({ retry }: { error: unknown; retry: () => void }) {
  return (
    <main id="main-content" className="centered-state">
      <h1>Evidence is temporarily unavailable</h1>
      <p>The console could not refresh this view. No financial state has been labelled failed.</p>
      <button className="button button-primary" type="button" onClick={() => retry()}>
        Retry evidence load
      </button>
    </main>
  );
}
