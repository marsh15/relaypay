import { expect, test } from "@playwright/test";

import { currentReply } from "@/components/casework/disputes";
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

test("the dispute page is about the package that was sent, and otherwise about the newest draft", () => {
  const drafts = [{ id: "new" }, { id: "old" }];
  const reply = (...states: Array<[status: string, submission: string | null]>) => {
    const packages = states.map(([status, submission], index) => ({
      name: `${states.length - index}`,
      status,
      draftId: index === states.length - 1 ? "old" : "new",
      submission: submission ? { status: submission } : null,
    }));
    const { frozen, draft } = currentReply(packages, drafts);
    return `${frozen?.name ?? "no package"}, ${draft?.id}`;
  };
  expect(currentReply([], [])).toEqual({ frozen: null, draft: null });
  expect(reply()).toBe("no package, new");
  expect(reply(["INVALIDATED", null])).toBe("no package, new");
  expect(reply(["FROZEN", null], ["INVALIDATED", "FAILED"])).toBe("2, new");
  expect(reply(["APPROVED", "FAILED"])).toBe("1, new");
  // Earlier versions could draft, or even send, again after a package had been sent.
  expect(reply(["APPROVED", "SENT"])).toBe("1, old");
  expect(reply(["INVALIDATED", null], ["APPROVED", "AMBIGUOUS"])).toBe("1, old");
  expect(reply(["APPROVED", "SENT"], ["SUBMITTED", "SUCCEEDED"])).toBe("1, old");
});
