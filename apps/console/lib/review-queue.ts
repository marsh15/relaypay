import "server-only";

import { readList } from "@/lib/server-reads";
import type { Contradiction, ListPage, Payout, ProviderOperation } from "@/lib/types";

export const reviewPageSize = 25;

const shownContradictions = 10;

export function readContradictions(environmentId: string, loginPath: string) {
  return readList<ListPage<Contradiction>>(
    `/api/admin/v1/environments/${environmentId}/operations/contradictions?status=OPEN&limit=${shownContradictions}`,
    loginPath,
  );
}

/** What waits in one environment. Each list is null when the API could not answer. */
export function readReviewQueue(environmentId: string, loginPath: string, after?: string) {
  const list = `/api/admin/v1/environments/${environmentId}/operations`;
  const waiting = new URLSearchParams({ status: "REQUIRES_REVIEW", limit: String(reviewPageSize) });
  const operations = new URLSearchParams(waiting);
  if (after) operations.set("after", after);
  return Promise.all([
    readList<ListPage<ProviderOperation>>(`${list}/provider-operations?${operations}`, loginPath),
    readList<ListPage<Payout>>(`${list}/payouts?${waiting}`, loginPath),
  ]);
}

/** The API gives no totals, so a list that continues is counted as "25 or more". */
export function countOf(page: ListPage<unknown>, singular: string, plural = `${singular}s`): string {
  if (page.nextCursor) return `${page.data.length} or more ${plural}`;
  return `${page.data.length} ${page.data.length === 1 ? singular : plural}`;
}
