import { expect, test } from "@playwright/test";

import { stateTone } from "@/components/evidence/shared";
import { consoleLoginPath, safeConsoleDestination, withEnvironment } from "@/lib/console-redirect";
import { formatUtc } from "@/lib/format-time";
import { permissionsFor } from "@/lib/permissions";

const environment = `env_${"a".repeat(32)}`;

test("a sign-in round trip keeps a valid environment and drops anything else", () => {
  const next = new URL(consoleLoginPath("/risk", environment), "http://console.test").searchParams.get("next");
  expect(next).toBe(`/risk?environment=${environment}`);
  expect(safeConsoleDestination(next ?? undefined)).toBe(next);
  expect(withEnvironment("/risk", "../../session/me")).toBe("/risk");
  expect(withEnvironment("/risk", [environment, environment])).toBe("/risk");
});

test("each organisation role is offered only what the API accepts", () => {
  const none = { operate: false, decide: false, administer: false };
  expect(permissionsFor("ORGANISATION_ADMIN")).toEqual({ operate: true, decide: true, administer: true });
  expect(permissionsFor("OPERATIONS_ANALYST")).toEqual({ ...none, operate: true });
  expect(permissionsFor("APPROVER")).toEqual({ ...none, decide: true });
  for (const role of ["DEVELOPER", "VIEWER", null, undefined]) expect(permissionsFor(role)).toEqual(none);
});

test("timestamps are labelled UTC and closed states are not pencilled", () => {
  expect(formatUtc("2026-12-03T05:35:09+05:30")).toBe("3 Dec 2026, 00:05:09 UTC");
  expect(formatUtc("not a date")).toBe("not a date");
  expect(["PROCESSED", "RESOLVED", "EXECUTED", "REVOKED", "PENDING"].map(stateTone)).toEqual([
    "ink", "ink", "ink", "struck", "pencil",
  ]);
});
