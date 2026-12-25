export type Session = {
  userId: string | null;
  displayName: string;
  organisationId: string;
  organisationName: string | null;
  organisationRole: string | null;
  csrfToken: string;
  expiresAt: string | null;
};

export type Environment = { id: string; name: string; type: string; status: string };

/** One page of a cursor-paginated list. */
export type ListPage<T> = { data: T[]; nextCursor: string | null };

export type ProviderOperation = {
  id: string;
  kind: string;
  status: string;
  reviewReason: string | null;
  amount: number;
  paymentIntentId: string;
  attemptCount: number;
  lastSentAt: string | null;
  createdAt: string;
};

export type Payout = {
  id: string;
  amount: number;
  status: string;
  failureCode: string | null;
  reviewReason: string | null;
  attemptNumber: number | null;
  merchantAccountId: string;
  beneficiaryName: string;
  createdAt: string;
};

export type ApiError = {
  error?: {
    code?: string;
    message?: string;
    details?: Record<string, unknown> | null;
  };
};

export type ScenarioStep = { key: string; label: string; status: string };

export type ScenarioResult = {
  scenario_run_id: string;
  status: "RUNNING" | "SUCCEEDED" | "NEEDS_INSPECTION";
  correlation_id: string;
  payment_intent_id: string | null;
  steps: ScenarioStep[];
  assertions: Partial<Record<string, string | number | boolean | null>>;
  safe_error_code: string | null;
};

/** An audit entry about a finished result that later evidence contradicted. */
export type Contradiction = {
  id: string;
  action: string;
  targetId: string;
  status: "OPEN" | "RESOLVED";
  details: { recordedStatus?: string; paymentIntentId?: string; caseId?: string; amount?: number };
  resolutionNote: string | null;
  resolvedBy: string | null;
  resolvedAt: string | null;
  createdAt: string;
};
