import { formatPercent, type FeeTerms } from "@/lib/fees";
import { Money } from "./shared";

export function FeeRate({ terms }: { terms: FeeTerms }) {
  return (
    <>
      {formatPercent(terms.mdrBps)}
      {terms.fixedPaise > 0 ? <> + <Money paise={terms.fixedPaise} /></> : null}
    </>
  );
}

export function FeeLimits({ terms }: { terms: FeeTerms }) {
  const { minFeePaise: least, maxFeePaise: most } = terms;
  if (least === null && most === null) return "None";
  return (
    <>
      {least === null ? null : <div>At least <Money paise={least} /></div>}
      {most === null ? null : <div>At most <Money paise={most} /></div>}
    </>
  );
}
