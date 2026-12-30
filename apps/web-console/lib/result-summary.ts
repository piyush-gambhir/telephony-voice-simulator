import type { Result } from "./results";

export function isGraded(result: Result): boolean {
  return result.verdict === "passed" || result.verdict === "failed";
}

export function findingLine(results: Result[]): { lead: string; detail: string | null } | null {
  const graded = results.filter(isGraded);
  const failed = graded.filter((result) => result.verdict === "failed");
  const pending = results.filter((result) => result.verdict === "no_verdict").length;
  const waiting = pending ? `${pending} awaiting evidence.` : "";
  if (!failed.length) {
    if (!graded.length && !pending) return null;
    const queued = results.filter((result) => result.verdict === "queued").length;
    const queue = queued ? `${queued} queued for the next call.` : "";
    return {
      lead: graded.length ? `${graded.length} passed.` : waiting,
      detail: [graded.length ? waiting : "", queue].filter(Boolean).join(" ") || null,
    };
  }
  const byCheck = new Map<string, Set<string>>();
  for (const result of failed) {
    const check = result.reason.check;
    if (!check) continue;
    const scenarios = byCheck.get(check) ?? new Set<string>();
    scenarios.add(result.scenario);
    byCheck.set(check, scenarios);
  }
  const counts = [...byCheck.keys()].map((check) => ({
    check,
    rows: failed.filter((result) => result.reason.check === check).length,
    scenarios: byCheck.get(check)!.size,
  }));
  counts.sort((left, right) => right.rows - left.rows);
  const top = counts[0];
  const cause = top
    ? `${top.check} accounts for ${top.rows} of them across ${top.scenarios} ${top.scenarios === 1 ? "scenario" : "scenarios"}.`
    : "";
  return {
    lead: `${failed.length} of ${graded.length} graded ${graded.length === 1 ? "result" : "results"} failed.`,
    detail: [cause, waiting].filter(Boolean).join(" ") || null,
  };
}
