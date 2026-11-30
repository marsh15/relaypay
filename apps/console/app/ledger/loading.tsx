export default function LedgerLoading() {
  return (
    <main id="main-content" className="page page-operations" aria-busy="true">
      <h1>Loading ledger journals…</h1>
      <div className="operations-loading" role="status" aria-label="Loading ledger journals">
        <div /><div /><div />
      </div>
    </main>
  );
}
