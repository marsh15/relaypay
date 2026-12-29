import "server-only";

import { readList } from "@/lib/server-reads";

export type MerchantAccount = {
  id: string;
  reference: string;
  name: string;
  currency: string;
  status: string;
  isDefault: boolean;
};

/** The environment's merchant accounts, the default one first (at most 500). */
export function readMerchantAccounts(
  environmentId: string,
  loginPath: string,
): Promise<MerchantAccount[] | null> {
  return readList(`/api/admin/v1/environments/${environmentId}/merchant-accounts`, loginPath);
}

/** An account's name, or its identifier when the name could not be read. */
export function accountName(accounts: MerchantAccount[] | null, id: string | null): string {
  return accounts?.find((account) => account.id === id)?.name ?? id ?? "—";
}

/** What an account holds, in paise. */
export type Balances = {
  pending: number;
  available: number;
  reserved: number;
  receivable: number;
  payoutEligible: number;
};

export async function readBalancesBatch(
  environmentId: string,
  accountIds: string[],
  loginPath: string,
): Promise<(Balances & { merchantAccountId: string })[] | null> {
  if (!accountIds.length) return [];
  const query = new URLSearchParams();
  for (const id of accountIds) query.append("accountId", id);
  try {
    return await readList(`/api/admin/v1/environments/${environmentId}/merchant-account-balances?${query}`, loginPath);
  } catch (error) {
    // Keep the account list visible if the balance connection drops.
    if (error instanceof TypeError && error.cause) return null;
    throw error;
  }
}

export function readBalances(
  environmentId: string,
  accountId: string,
  loginPath: string,
): Promise<Balances | null> {
  return readList(
    `/api/admin/v1/environments/${environmentId}/merchant-accounts/${encodeURIComponent(accountId)}/balances`,
    loginPath,
  );
}
