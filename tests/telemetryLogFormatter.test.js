import assert from "node:assert/strict";
import test from "node:test";

import {
  convertTelemetryLogUnit,
  formatTelemetryLog,
  getMaximumIRInMOhms,
  getMinimumIRInMOhms,
  prepareTelemetryChartData,
} from "../src/utils/telemetryLogFormatter.js";

test("converts log readings from GOhm to MOhm without changing stored values", () => {
  const log = {
    reading_unit: "GΩ",
    ab_corrected: 0.11,
    bc_corrected: "",
  };

  const converted = convertTelemetryLogUnit(log, "MΩ");

  assert.equal(converted.ab_corrected, 110);
  assert.equal(converted.bc_corrected, "");
  assert.equal(converted.reading_unit, "MΩ");
  assert.equal(log.ab_corrected, 0.11);
});

test("converts log readings from MOhm to GOhm", () => {
  const log = {
    reading_unit: "MΩ",
    ab_corrected: 110,
    bc_corrected: 5,
  };

  const converted = convertTelemetryLogUnit(log, "GΩ");

  assert.equal(converted.ab_corrected, "0.110");
  assert.equal(converted.bc_corrected, "0.005");
  assert.equal(converted.reading_unit, "GΩ");
});

test("formats GOhm readings to three decimal places", () => {
  const log = {
    reading_unit: "GΩ",
    ab_corrected: 1.25,
    bc_corrected: 0.0049,
  };

  const converted = convertTelemetryLogUnit(log, "GΩ");

  assert.equal(converted.ab_corrected, "1.250");
  assert.equal(converted.bc_corrected, "0.005");
  assert.equal(log.ab_corrected, 1.25);
});

test("finds the lowest line reading and converts it from GOhm to MOhm", () => {
  const minimum = getMinimumIRInMOhms({
    reading_unit: "GΩ",
    ab_corrected: 0.14,
    bc_corrected: 0.168,
    ca_corrected: 0.188,
    ag_corrected: 0.428,
    bg_corrected: 0.410,
    cg_corrected: 0.475,
  });

  assert.equal(minimum, 140);
  assert.equal(getMaximumIRInMOhms({
    reading_unit: "GΩ",
    ab_corrected: 0.14,
    bc_corrected: 0.168,
    ca_corrected: 0.188,
    ag_corrected: 0.428,
    bg_corrected: 0.410,
    cg_corrected: 0.475,
  }), 475);
});

test("returns no minimum when a test has no valid line readings", () => {
  const minimum = getMinimumIRInMOhms({
    reading_unit: "MΩ",
    ab_corrected: "",
    bc_corrected: "",
    ca_corrected: "",
    ag_corrected: "",
    bg_corrected: "",
    cg_corrected: "",
  });

  assert.equal(minimum, null);
});

test("does not evaluate a test with an incomplete set of line readings", () => {
  const minimum = getMinimumIRInMOhms({
    reading_unit: "MΩ",
    ab_corrected: 140,
    bc_corrected: 168,
    ca_corrected: 188,
    ag_corrected: 428,
    bg_corrected: 410,
    cg_corrected: "",
  });

  assert.equal(minimum, null);
});

test("normalizes chart readings to MOhm and preserves missing readings as gaps", () => {
  const [record] = prepareTelemetryChartData([{
    reading_unit: "GΩ",
    ab_corrected: 0.14,
    bc_corrected: "",
    ca_corrected: 0.188,
    ag_corrected: "",
    bg_corrected: null,
    cg_corrected: 0.475,
    ir_min: "",
  }]);

  assert.equal(record.ab_corrected, 140);
  assert.equal(record.cg_corrected, 475);
  assert.equal(record.bc_corrected, null);
  assert.equal(record.ag_corrected, null);
  assert.equal(record.ir_min, null);
});

test("keeps Arduino readings unchanged while deriving display status", () => {
  const record = formatTelemetryLog({
    id: "history-1",
    timestamp: "2026-11-20T10:00:00Z",
    motorId: "motor-001",
    motorVoltage: 480,
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: true,
    zeroVoltageSafe: true,
    testVoltage: 1000,
    raw_ab: 0,
    raw_bc: 2.34567,
    raw_ca: 2.6,
    raw_ag: 2.7,
    raw_bg: 2.8,
    raw_cg: 2.9,
  });

  assert.equal(record.ab_corrected, 0);
  assert.equal(record.bc_corrected, 2.34567);
  assert.equal(record.ca_corrected, 2.6);
  assert.equal(record.ag_corrected, 2.7);
  assert.equal(record.bg_corrected, 2.8);
  assert.equal(record.cg_corrected, 2.9);
  assert.equal(record.test_voltage, 1000);
  assert.equal(record.motor_status, "MAINTENANCE ALERT");
  assert.equal(record.temperature, "");
});

test("does not fill missing Arduino readings with sample values", () => {
  const record = formatTelemetryLog({
    motorId: "motor-001",
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: true,
    zeroVoltageSafe: true,
  });

  assert.equal(record.ab_corrected, "");
  assert.equal(record.cg_corrected, "");
  assert.equal(record.test_voltage, "");
  assert.equal(record.motor_status, "NOT PROVIDED");
});

test("shows normal status when every raw reading is at least 5 MOhm", () => {
  const record = formatTelemetryLog({
    motorId: "motor-001",
    motorVoltage: 480,
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: true,
    zeroVoltageSafe: true,
    raw_ab: 5,
    raw_bc: 5.1,
    raw_ca: 5.2,
    raw_ag: 5.3,
    raw_bg: 5.4,
    raw_cg: 5.5,
  });

  assert.equal(record.motor_status, "NORMAL");
  assert.equal(record.ab_corrected, 5);
});

test("shows maintenance when any raw reading is below 5 MOhm", () => {
  const record = formatTelemetryLog({
    motorId: "motor-001",
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: true,
    zeroVoltageSafe: true,
    raw_ab: 6,
    raw_bc: 6,
    raw_ca: 4.99,
    raw_ag: 6,
    raw_bg: 6,
    raw_cg: 6,
  });

  assert.equal(record.motor_status, "MAINTENANCE ALERT");
  assert.equal(record.ca_corrected, 4.99);
});

test("displays OCR readings in GOhm while deriving status from MOhm values", () => {
  const record = formatTelemetryLog({
    source: "ocr",
    measurementUnit: "GΩ",
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: true,
    zeroVoltageSafe: true,
    raw_ab: 1250,
    raw_bc: 1500,
    raw_ca: 4.9,
    raw_ag: 2000,
    raw_bg: 2250,
    raw_cg: 2500,
    raw_ab_GOhm: 1.25,
    raw_bc_GOhm: 1.5,
    raw_ca_GOhm: 0.0049,
    raw_ag_GOhm: 2,
    raw_bg_GOhm: 2.25,
    raw_cg_GOhm: 2.5,
  });

  assert.equal(record.ab_corrected, 1.25);
  assert.equal(record.ca_corrected, 0.0049);
  assert.equal(record.reading_unit, "GΩ");
  assert.equal(record.motor_status, "MAINTENANCE ALERT");
});

test("reports a failed safety interlock without requiring measurements", () => {
  const record = formatTelemetryLog({
    motorId: "motor-001",
    employeeId: "EMP-2026-014",
    operatorName: "Ari Tech",
    ncAuxSafe: false,
    zeroVoltageSafe: true,
  });

  assert.equal(record.motor_status, "SAFETY INTERLOCK FAILED");
  assert.equal(record.ab_corrected, "");
});

test("keeps temperature correction for non-Arduino history records", () => {
  const record = formatTelemetryLog({
    raw_ab: 2,
    temperatureC: 50,
  });

  assert.equal(record.ab_corrected, 1);
});
