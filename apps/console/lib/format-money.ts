/** Whole paise as Indian rupees, such as "−₹1,23,456.70". */
export function formatRupees(paise: number): string {
  const rupees = (Math.abs(paise) / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 });
  return `${paise < 0 ? "−" : ""}₹${rupees}`;
}
