export default function BalancesLoading() {
  return (
    <main id="main-content" className="page page-operations" aria-busy="true">
      <h1>Loading balances…</h1>
      <div className="operations-loading" role="status" aria-label="Loading balances">
        <div /><div /><div />
      </div>
    </main>
  );
}
