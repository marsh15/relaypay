export type FeeTerms = {
  mdrBps: number;
  fixedPaise: number;
  gstBps: number;
  minFeePaise: number | null;
  maxFeePaise: number | null;
};

/** One appended version of an account's fee terms. The API decides its status. */
export type FeeVersion = FeeTerms & { id: string; version: number; status: string; effectiveFrom: string };

const wholeRate = 10_000;

/** The nearest whole number, exact halves upward, computed in integers only. */
function roundHalfUp(numerator: number, denominator: number): number {
  const doubled = 2 * numerator + denominator;
  return (doubled - (doubled % (2 * denominator))) / (2 * denominator);
}

/** The rule of packages/relaypay/fees/calculator.py. Every amount is in whole paise. */
export function captureFee(amount: number, terms: FeeTerms): { fee: number; gst: number; net: number } {
  let fee = roundHalfUp(amount * terms.mdrBps, wholeRate) + terms.fixedPaise;
  if (terms.minFeePaise !== null) fee = Math.max(fee, terms.minFeePaise);
  if (terms.maxFeePaise !== null) fee = Math.min(fee, terms.maxFeePaise);
  const gst = roundHalfUp(fee * terms.gstBps, wholeRate);
  return { fee, gst, net: amount - fee - gst };
}

/** Rupees to paise, or percent to basis points: "12.5" becomes 1250. Null when it is not a number. */
export function parseHundredths(text: string): number | null {
  const match = /^(\d{1,10})(?:\.(\d{1,2}))?$/.exec(text.replaceAll(",", "").trim());
  return match ? Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0")) : null;
}

/** The text parseHundredths reads back as the same number. */
export function formatHundredths(value: number): string {
  const fraction = value % 100;
  return `${(value - fraction) / 100}.${String(fraction).padStart(2, "0")}`;
}

export function formatPercent(bps: number): string {
  const fraction = bps % 100;
  return `${(bps - fraction) / 100}${fraction ? `.${String(fraction).padStart(2, "0")}` : ""}%`;
}
