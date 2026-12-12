const MINIMUM_SAFE_IR_MOHMS = 5;
const NORMAL_IR_MOHMS = 100;
const OPEN_LEAD_CHECK_IR_MOHMS = 5000;

export function evaluateInsulationStatus(minimumIR, maximumIR) {
  const status = minimumIR < MINIMUM_SAFE_IR_MOHMS
    ? "Warning"
    : minimumIR < NORMAL_IR_MOHMS
      ? "Maintenance Required"
      : "Normal";

  return {
    status,
    isSafe: minimumIR >= MINIMUM_SAFE_IR_MOHMS,
    requiresLeadCheck: maximumIR >= OPEN_LEAD_CHECK_IR_MOHMS,
  };
}
