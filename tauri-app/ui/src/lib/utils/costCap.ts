/** What a task's plan or approval card says about model charges; every figure was measured by the daemon. */
export interface PlanCost {
  task_id: string;
  line: string;
  details: string[];
  /** False where a dollar limit means nothing (a local model, a subscription) or nobody could set it. */
  can_cap: boolean;
  cap_usd: number | null;
}

export type CapEntry = { ok: true; usd: number | null } | { ok: false };

export function planCostFrom(value: unknown): PlanCost | undefined {
  if (!value || typeof value !== "object") return undefined;
  const cost = value as Record<string, unknown>;
  if (typeof cost.line !== "string" || !cost.line) return undefined;
  return {
    task_id: String(cost.task_id ?? ""),
    line: cost.line,
    details: Array.isArray(cost.details) ? cost.details.map(String) : [],
    can_cap: cost.can_cap === true,
    cap_usd: typeof cost.cap_usd === "number" && cost.cap_usd > 0 ? cost.cap_usd : null,
  };
}

/** The amount someone typed: empty or 0 means no limit; "0,50" and "$0.50" are read as 0.50. */
export function parseCap(text: string): CapEntry {
  const plain = text
    .trim()
    .replace(/^\$\s*/, "")
    .replace(",", ".");
  if (!plain) return { ok: true, usd: null };
  if (!/^(\d+(\.\d*)?|\.\d+)$/.test(plain)) return { ok: false };
  const usd = Number(plain);
  return Number.isFinite(usd) ? { ok: true, usd: usd === 0 ? null : usd } : { ok: false };
}

/** An amount in a sentence, written as the daemon writes it (`usd_text` in pilot/models/task_cost.py). */
export function usdText(usd: number): string {
  if (usd > 0 && usd < 0.0001) return "less than $0.0001";
  const [whole, cents = ""] = usd.toFixed(usd >= 0.01 ? 3 : 4).split(".");
  return `$${whole}.${cents.replace(/0+$/, "").padEnd(2, "0")}`;
}

/** An amount for the limit's text field, as exact as the limit is. */
export function capText(usd: number | null | undefined): string {
  if (!usd) return "";
  const text = usd.toFixed(4).replace(/0+$/, "");
  const [whole, cents = ""] = text.split(".");
  return `${whole}.${cents.padEnd(2, "0")}`;
}
