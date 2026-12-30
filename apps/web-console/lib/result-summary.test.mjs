import assert from "node:assert/strict";
import test from "node:test";
import { findingLine } from "./result-summary.ts";

test("a result without a verdict is waiting for evidence", () => {
  assert.deepEqual(findingLine([{ verdict: "no_verdict" }]), {
    lead: "1 awaiting evidence.",
    detail: null,
  });
});

test("pending evidence and queued calls stay separate from passes", () => {
  assert.deepEqual(findingLine([{ verdict: "passed" }, { verdict: "no_verdict" }, { verdict: "queued" }]), {
    lead: "1 passed.",
    detail: "1 awaiting evidence. 1 queued for the next call.",
  });
});

test("the failure denominator includes only passes and failures", () => {
  const finding = findingLine([
    { verdict: "failed", reason: { check: null } },
    { verdict: "passed" },
    { verdict: "no_verdict" },
    { verdict: "running" },
    { verdict: "queued" },
  ]);
  assert.deepEqual(finding, {
    lead: "1 of 2 graded results failed.",
    detail: "1 awaiting evidence.",
  });
});
