import assert from "node:assert/strict";
import test from "node:test";

import { evaluateInsulationStatus } from "../src/utils/insulationEvaluation.js";

test("classifies readings at the warning and maintenance boundaries", () => {
  assert.deepEqual(evaluateInsulationStatus(4.999, 4.999), {
    status: "Warning",
    isSafe: false,
    requiresLeadCheck: false,
  });
  assert.equal(evaluateInsulationStatus(5, 5).status, "Maintenance Required");
  assert.equal(evaluateInsulationStatus(99.9, 99.9).status, "Maintenance Required");
  assert.equal(evaluateInsulationStatus(99.999, 99.999).status, "Maintenance Required");
  assert.equal(evaluateInsulationStatus(100, 100).status, "Normal");
});

test("flags a high individual lead while retaining the minimum-based status", () => {
  const result = evaluateInsulationStatus(140, 5000);

  assert.equal(result.status, "Normal");
  assert.equal(result.isSafe, true);
  assert.equal(result.requiresLeadCheck, true);
});

test("does not flag lead checks below 5000 MOhm", () => {
  assert.equal(evaluateInsulationStatus(100, 4999.999).requiresLeadCheck, false);
});
