import type { MerchantAccount } from "@/lib/merchant-accounts";

/** Narrows a list to one merchant account; sits inside the page's own filter form. */
export function AccountFilter({
  accounts,
  selected,
}: {
  accounts: MerchantAccount[] | null;
  selected: string | undefined;
}) {
  const listed = accounts?.some((account) => account.id === selected) ?? false;
  return (
    <span className="filter-field">
      <label htmlFor="merchant-account">Merchant account</label>
      <select id="merchant-account" name="merchantAccountId" defaultValue={selected ?? ""}>
        <option value="">All accounts</option>
        {selected && !listed ? <option value={selected}>{selected}</option> : null}
        {accounts?.map((account) => (
          <option value={account.id} key={account.id}>{account.name}</option>
        ))}
      </select>
    </span>
  );
}
