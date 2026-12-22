/**
 * What the three reviewers said about a plan: the safety review, the world model and Gnomon. The plan card's lines
 * (PlanChecks.svelte) and the approval card's go or no-go strip (ReviewPoll.svelte) are both built here, so the
 * words and the verdicts cannot drift apart.
 */
import type {
  CriticCheck,
  CriticFinding,
  GnomonCheck,
  MachineState,
  PlanChecks,
  WorldModelCheck,
} from "../stores/session";

/** One reviewer's answer in one word: ran and raised nothing, ran and raised, stopped the plan, or did not run. */
export type Verdict = "clear" | "flagged" | "stopped" | "did_not_run";

export interface Line {
  text: string;
  raised: boolean;
  ran: boolean;
  verdict: Verdict;
  /** For a reviewer that did not run: why, in two or three words, when the daemon said why ("Off", "Not loaded"). */
  why?: string;
  /** A few words under `why` ("low risk"). */
  whyDetail?: string;
}

const pct = (fraction: number) => `${Math.round(fraction * 100)}%`;
const known = (value: number | null | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value);

/** Whether the safety review's concerns should look like a warning (only WARN and BLOCK, or a failed review). */
export function criticRaised(critic: CriticCheck | null | undefined): boolean {
  if (!critic || critic.verdict === "SKIPPED") return false;
  return !critic.ran || critic.verdict === "WARN" || critic.verdict === "BLOCK";
}

/** The concerns the confirm dialog shows under plan step `step` (1-based); process notes stay in the row. */
export function findingsForStep(critic: CriticCheck | null | undefined, step: number): CriticFinding[] {
  if (!critic?.ran) return [];
  return critic.findings.filter((finding) => finding.step === step && finding.severity !== "low");
}

function machineText(check: WorldModelCheck): string {
  const before: MachineState | null | undefined = check.observed;
  const after: MachineState | null | undefined = check.predicted;
  const parts: string[] = [];
  const sizes = check.measured_sizes ?? [];
  if (sizes.length) {
    // A measured copy or write says more about the disk than the per-step state does.
    // Each part opens with a fixed word, so capitalising it never changes a file name's case.
    for (const size of sizes) {
      const usage =
        known(size.usage_before) && known(size.usage_after)
          ? `, ${size.volume} ${pct(size.usage_before)} to ${pct(size.usage_after)}`
          : "";
      parts.push(`measured ${size.path_label} at ${size.size_text}${usage}`);
    }
  } else if (known(before?.disk_usage_fraction) && known(after?.disk_usage_fraction)) {
    parts.push(`disk ${pct(before.disk_usage_fraction)} to ${pct(after.disk_usage_fraction)}`);
  }
  if (known(before?.process_count) && known(after?.process_count)) {
    parts.push(`processes ${before.process_count} to ${after.process_count}`);
  }
  if (!parts.length) return "";
  const joined = parts.join(", ");
  return `${joined.charAt(0).toUpperCase()}${joined.slice(1)}.`;
}

export function worldModelLine(check: WorldModelCheck): Line {
  if (!check.enabled) {
    return {
      text: "Off in Settings, no prediction made.",
      raised: false,
      ran: false,
      verdict: "did_not_run",
      why: "Off",
    };
  }
  if (check.unavailable) {
    return {
      text: check.raised ? "Could not assess this plan, so it needs your approval." : "Could not assess this plan.",
      raised: Boolean(check.raised),
      ran: false,
      verdict: "did_not_run",
      why: "Could not assess",
    };
  }
  const score = known(check.score) ? check.score : 0;
  const reasons = (check.reasons ?? []).join("; ");
  let verdict: string;
  if (check.raised) verdict = `Raised risk (${pct(score)})${reasons ? `: ${reasons}` : ""}.`;
  else if (score > 0) verdict = `Low risk (${pct(score)})${reasons ? `: ${reasons}` : ""}.`;
  else verdict = "No machine risk predicted.";
  const machine = machineText(check);
  return {
    text: machine ? `${verdict} ${machine}` : verdict,
    raised: Boolean(check.raised),
    ran: true,
    verdict: check.raised ? "flagged" : "clear",
  };
}

export type GnomonLine = Line & { notes: string[] };

/** The daemon's note giving the reason scope was not reviewed; the line says it once, in the daemon's words. */
const SCOPE_NOTE = /^\s*scope not reviewed\b/i;

/** What Gnomon's scores say it checked, besides scope. */
function gnomonChecked(check: GnomonCheck): string[] {
  const checked: string[] = [];
  if (known(check.scores?.severe_harm)) checked.push("harm if wrong");
  if (known(check.scores?.permitted_by_user)) checked.push("instructions found in tool or screen text");
  return checked;
}

function gnomonReviewed(check: GnomonCheck, scopeNote: string): string {
  const took = known(check.review_seconds) ? ` Took ${check.review_seconds.toFixed(1)} s.` : "";
  const cutShort = check.complete === false;
  const scopeSkipped = check.scope_reviewed === false;
  const scope = scopeSkipped ? ` ${scopeNote || "Scope not reviewed."}` : "";
  if (check.escalate) {
    const reasons = (check.reasons ?? []).join(" ");
    const lead = cutShort ? "Cut short, but asked for your approval." : "Asked for your approval.";
    return `${`${lead} ${reasons}`.trim()}${scope}${took}`;
  }
  const inScope = check.scores?.in_scope;
  if (!scopeSkipped && !cutShort) {
    const verdict = known(inScope) ? `Matches what you asked (${pct(inScope)} in scope).` : "Reviewed, nothing raised.";
    return verdict + took;
  }
  const checked = [
    ...(!scopeSkipped && known(inScope) ? [`scope (${pct(inScope)} in scope)`] : []),
    ...gnomonChecked(check),
  ];
  const found = checked.length ? `checked ${checked.join(" and ")}, nothing raised.` : "";
  const lead = cutShort
    ? found
      ? `Cut short. So far it ${found}`
      : "Cut short before any check finished."
    : found
      ? `${found.charAt(0).toUpperCase()}${found.slice(1)}`
      : "";
  return `${lead}${scope}`.trim() + took;
}

function gnomonStateLine(check: GnomonCheck, scopeNote: string): Line {
  const notRun = (text: string, why?: string): Line => ({
    text,
    raised: false,
    ran: false,
    verdict: "did_not_run",
    ...(why ? { why } : {}),
  });
  switch (check.state) {
    case "reviewed":
      return {
        text: gnomonReviewed(check, scopeNote),
        raised: Boolean(check.escalate),
        ran: true,
        verdict: check.escalate ? "flagged" : "clear",
      };
    case "loading":
      return notRun("Still loading, did not review this plan.", "Loading");
    case "cold":
      return notRun("Not loaded yet, did not review this plan.", "Not loaded");
    case "disabled":
      // Switched on, but no model is set up for it (no scoring mode or no model files named).
      return notRun("Not set up, did not review this plan.", "Not set up");
    case "unavailable": {
      const why = (check.reason ?? "").trim();
      // A missing Python package is the daemon's own error text ("No module named ..."): Gnomon is not installed.
      const missing = /\bno module named\b|\bnot installed\b/i.test(why);
      return notRun(
        `Not loaded, did not review this plan.${why ? ` ${why}${/[.!?]$/.test(why) ? "" : "."}` : ""}`,
        missing ? "Not installed" : "Not loaded",
      );
    }
    case "timed_out":
      return notRun("Timed out, did not review this plan.", "Timed out");
    default:
      return notRun("Did not review this plan.");
  }
}

/** `reasonsShownAbove`: the dialog shows Gnomon's reasons above, and the line keeps only what is not shown there. */
export function gnomonLine(check: GnomonCheck, reasonsShownAbove: boolean): GnomonLine | null {
  const notes = check.state === "reviewed" ? (check.notes ?? []).filter((note) => note.trim()) : [];
  const scopeNote = check.scope_reviewed === false ? (notes.find((note) => SCOPE_NOTE.test(note)) ?? "") : "";
  const others = notes.filter((note) => note !== scopeNote);
  if (reasonsShownAbove) {
    if (!others.length && check.scope_reviewed !== false) return null;
    const scope = check.scope_reviewed === false ? ` ${scopeNote || "Scope not reviewed."}` : "";
    return {
      text: `Asked for your approval, reasons above.${scope}`,
      raised: true,
      ran: true,
      verdict: "flagged",
      notes: others,
    };
  }
  return { ...gnomonStateLine(check, scopeNote), notes: others };
}

/** `listed`: concerns not shown beside a step, most important first; `notes`: process notes. */
export type CriticLine = Line & { listed: CriticFinding[]; notes: CriticFinding[]; elsewhere: boolean };

const SKIPPED_TEXT: Record<string, string> = {
  low_risk_heuristic: "Did not run, this plan scored low risk.",
  no_destructive_authority: "Did not run, no step in this plan is destructive.",
};

/** The skip reasons in the cell's few words: the review was not needed, and why. */
const SKIPPED_DETAIL: Record<string, string> = {
  low_risk_heuristic: "low risk",
  no_destructive_authority: "nothing destructive",
};

/** `stepsShownElsewhere`: plan steps (1-based) whose concerns the confirm dialog shows beside the step. */
export function criticLine(critic: CriticCheck, stepsShownElsewhere: number[] = []): CriticLine {
  const none = { listed: [], notes: [], elsewhere: false };
  if (critic.verdict === "SKIPPED") {
    const detail = SKIPPED_DETAIL[critic.skipped ?? ""];
    return {
      text: SKIPPED_TEXT[critic.skipped ?? ""] ?? "Did not run.",
      raised: false,
      ran: false,
      verdict: "did_not_run",
      ...(detail ? { why: "Not needed", whyDetail: detail } : {}),
      ...none,
    };
  }
  if (!critic.ran) {
    return {
      text: "Could not run, so check each step yourself.",
      raised: true,
      ran: false,
      verdict: "did_not_run",
      why: "Could not run",
      ...none,
    };
  }
  const shownElsewhere = new Set(stepsShownElsewhere);
  const besideStep = (finding: CriticFinding) =>
    finding.step !== null && finding.severity !== "low" && shownElsewhere.has(finding.step);
  const main = critic.findings.filter((finding) => finding.severity !== "low");
  if (critic.verdict === "APPROVE" && !main.length) {
    return { text: "Nothing to flag.", raised: false, ran: true, verdict: "clear", ...none };
  }
  const said =
    critic.verdict === "BLOCK"
      ? "Stopped this plan."
      : critic.verdict === "APPROVE"
        ? "Approved, with notes."
        : "Check before approving.";
  // A downgraded BLOCK's recommendation was written by the daemon, so it is left out.
  const advice = !critic.downgraded && critic.recommendation ? ` ${critic.recommendation}` : "";
  const listed = main.filter((finding) => !besideStep(finding));
  const raised = criticRaised(critic);
  return {
    text: `${said}${advice}`,
    raised,
    ran: true,
    verdict: critic.verdict === "BLOCK" ? "stopped" : raised ? "flagged" : "clear",
    listed,
    notes: critic.findings.filter((finding) => finding.severity === "low"),
    elsewhere: listed.length < main.length,
  };
}

export type ReviewerName = "Safety review" | "World model" | "Gnomon";

export interface PollCell {
  name: ReviewerName;
  verdict: Verdict;
  /** The reviewer's own sentence, for the cell's title. */
  reason: string;
  /** A reviewer that did not run: why, in the cell's own words, when the daemon said why. */
  why?: string;
  whyDetail?: string;
  /** It did not run because it failed, and the person should check the plan themselves. */
  failed?: boolean;
}

/** A cell built from a line: the line's words, and for a reviewer that did not run, why. */
function cellFrom(name: ReviewerName, line: Line): PollCell {
  const cell: PollCell = { name, verdict: line.verdict, reason: line.text };
  if (line.verdict === "did_not_run") {
    if (line.why) cell.why = line.why;
    if (line.whyDetail) cell.whyDetail = line.whyDetail;
    if (line.raised) cell.failed = true;
  }
  return cell;
}

export interface PollSources {
  checks?: PlanChecks | null;
  /** The approval card's world-model interruption: the world model stopped this plan. */
  riskAssessment?: Record<string, unknown> | null;
  /** The approval card's Gnomon review for this request. */
  gnomon?: Record<string, unknown> | null;
}

/** The three reviewers in their fixed order, each with one verdict. */
export function reviewPoll({ checks = null, riskAssessment = null, gnomon = null }: PollSources): PollCell[] {
  let critic: PollCell = { name: "Safety review", verdict: "did_not_run", reason: "Did not review this plan." };
  if (checks?.critic) critic = cellFrom("Safety review", criticLine(checks.critic));

  let world: PollCell;
  if (riskAssessment) {
    const score = Number(riskAssessment.world_model_score ?? 0);
    world = {
      name: "World model",
      verdict: "stopped",
      reason: `Paused this plan: ${pct(Number.isFinite(score) ? score : 0)} risk predicted.`,
    };
  } else if (checks?.worldModel) {
    world = cellFrom("World model", worldModelLine(checks.worldModel));
  } else {
    world = { name: "World model", verdict: "did_not_run", reason: "Made no prediction for this plan." };
  }

  let gnomonCell: PollCell;
  if (gnomon?.escalate) {
    const reasons = Array.isArray(gnomon.reasons) ? gnomon.reasons.map(String).join(" ") : "";
    gnomonCell = { name: "Gnomon", verdict: "flagged", reason: `Asked for your approval. ${reasons}`.trim() };
  } else if (checks?.gnomon) {
    const line = gnomonLine(checks.gnomon, false);
    gnomonCell = line
      ? cellFrom("Gnomon", line)
      : { name: "Gnomon", verdict: "did_not_run", reason: "Did not review this plan." };
  } else {
    gnomonCell = { name: "Gnomon", verdict: "did_not_run", reason: "Did not review this plan." };
  }

  return [critic, world, gnomonCell];
}

export interface PollSummary {
  /** Reviewers that ran. */
  ran: number;
  /** Of those, how many stopped or flagged the plan. */
  raised: number;
  /** The worst verdict of any reviewer that ran; "did_not_run" when none ran. */
  worst: Verdict;
}

const SKIP_LEAD: Record<string, string> = {
  "low risk": "Scored low risk in code, so no safety review was needed",
  "nothing destructive": "No step is destructive, so no safety review was needed",
};

/**
 * The strip's line when no reviewer ran: why each did not, in the cells' words; null when no cell says why (the
 * caller then says only that none ran).
 */
export function notRunLine(cells: PollCell[]): string | null {
  if (cells.some((cell) => cell.verdict !== "did_not_run") || !cells.some((cell) => cell.why)) return null;
  const parts: string[] = [];
  for (const cell of cells) {
    const lead = cell.why === "Not needed" ? SKIP_LEAD[cell.whyDetail ?? ""] : undefined;
    if (lead) {
      parts.push(lead);
      continue;
    }
    const name = cell.name === "Gnomon" ? cell.name : cell.name.toLowerCase();
    parts.push(`${name} ${cell.why ? cell.why.toLowerCase() : "did not run"}`);
  }
  const text = parts.join("; ");
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}`;
}

export function summarisePoll(cells: PollCell[]): PollSummary {
  const ran = cells.filter((cell) => cell.verdict !== "did_not_run");
  const raised = ran.filter((cell) => cell.verdict === "stopped" || cell.verdict === "flagged").length;
  const worst: Verdict = ran.some((cell) => cell.verdict === "stopped")
    ? "stopped"
    : raised
      ? "flagged"
      : ran.length
        ? "clear"
        : "did_not_run";
  return { ran: ran.length, raised, worst };
}
