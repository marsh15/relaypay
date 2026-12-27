/** Each mismatch type as a count reads ("3 with a different amount"), and as a sentence. */
const types: Record<string, [counted: string, meaning: string]> = {
  AMOUNT_MISMATCH: ["with a different amount", "The statement and RelayPay give different amounts."],
  CURRENCY_MISMATCH: ["with a different currency", "The statement and RelayPay give different currencies."],
  STATUS_MISMATCH: ["with a different result", "The statement and RelayPay disagree on whether it happened."],
  FEE_MISMATCH: ["with a different fee", "The provider kept another fee than RelayPay charged."],
  TAX_MISMATCH: ["with a different tax", "The provider kept another tax than RelayPay charged."],
  TIMING: ["dated more than a day apart", "The statement and RelayPay date it more than a day apart."],
  MISSING_PROVIDER_TRANSACTION: ["missing from the statement", "RelayPay has it and the statement does not."],
  MISSING_INTERNAL_TRANSACTION: ["only in the statement", "The statement has it and RelayPay does not."],
  MISSING_INTERNAL_JOURNAL: ["without a journal", "RelayPay finished it and never booked it."],
  DUPLICATE_PROVIDER_EFFECT: ["listed twice", "The statement lists the same request twice."],
};

export function mismatchCounted(type: string): string {
  return types[type]?.[0] ?? type.replaceAll("_", " ").toLowerCase();
}

export function mismatchMeaning(type: string): string {
  return types[type]?.[1] ?? type.replaceAll("_", " ").toLowerCase();
}
