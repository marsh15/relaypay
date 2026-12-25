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
