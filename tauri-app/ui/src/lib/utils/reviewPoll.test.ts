import { describe, expect, it } from "vitest";
import type { CriticCheck, GnomonCheck, PlanChecks, WorldModelCheck } from "../stores/session";
import { notRunLine, reviewPoll, summarisePoll, type PollSources, type Verdict } from "./reviewPoll";

const critic = (verdict: string, extra: Partial<CriticCheck> = {}): CriticCheck => ({
  verdict,
  ran: true,
  findings: [],
  recommendation: "",
  ...extra,
});
const world = (extra: Partial<WorldModelCheck>): WorldModelCheck => ({ enabled: true, score: 0.1, ...extra });
const gnomon = (extra: Partial<GnomonCheck>): GnomonCheck => ({ state: "reviewed", ...extra });

function verdicts(checks: PlanChecks | null, dialog: Omit<PollSources, "checks"> = {}): Verdict[] {
  return reviewPoll({ checks, ...dialog }).map((cell) => cell.verdict);
}

describe("reviewPoll", () => {
  it("keeps the reviewers in a fixed order", () => {
    expect(reviewPoll({ checks: null }).map((cell) => cell.name)).toEqual(["Safety review", "World model", "Gnomon"]);
  });

  it("maps the safety review's verdicts", () => {
    const concern = { findings: [{ step: 1, severity: "high" as const, text: "Overwrites the invented report." }] };
    const note = { findings: [{ step: 1, severity: "low" as const, text: "Runs twice as long as usual." }] };
    expect(verdicts({ critic: critic("APPROVE") })[0]).toBe("clear");
    expect(verdicts({ critic: critic("WARN", concern) })[0]).toBe("flagged");
    expect(verdicts({ critic: critic("BLOCK", concern) })[0]).toBe("stopped");
    expect(verdicts({ critic: critic("APPROVE", note) })[0]).toBe("clear"); // a note-only approval is still clear
  });

  it("says the safety review did not run when it was skipped or failed, with the reason", () => {
    const lowRisk = critic("SKIPPED", { ran: false, skipped: "low_risk_heuristic" });
    const skipped = reviewPoll({ checks: { critic: lowRisk } });
    expect(skipped[0]).toMatchObject({ verdict: "did_not_run", reason: "Did not run, this plan scored low risk." });
    expect(verdicts({ critic: critic("WARN", { ran: false }) })[0]).toBe("did_not_run");
    expect(verdicts({})[0]).toBe("did_not_run");
  });

  it("maps the world model: raised is flagged, its interruption is stopped, off or unavailable did not run", () => {
    expect(verdicts({ worldModel: world({ raised: false }) })[1]).toBe("clear");
    expect(verdicts({ worldModel: world({ raised: true, score: 0.8 }) })[1]).toBe("flagged");
    expect(verdicts({ worldModel: { enabled: false } })[1]).toBe("did_not_run");
    expect(verdicts({ worldModel: world({ unavailable: true, raised: true }) })[1]).toBe("did_not_run");
    const stopped = reviewPoll({ checks: { worldModel: world({}) }, riskAssessment: { world_model_score: 0.8 } });
    expect(stopped[1]).toMatchObject({ verdict: "stopped", reason: "Paused this plan: 80% risk predicted." });
  });

  it("maps Gnomon: escalated is flagged, reviewed is clear, every other state did not run", () => {
    expect(verdicts({ gnomon: gnomon({ escalate: true, reasons: ["Out of scope."] }) })[2]).toBe("flagged");
    expect(verdicts({ gnomon: gnomon({ scores: { in_scope: 0.97 } }) })[2]).toBe("clear");
    for (const state of ["loading", "cold", "unavailable", "timed_out", "skipped"]) {
      expect(verdicts({ gnomon: gnomon({ state }) })[2]).toBe("did_not_run");
    }
    expect(verdicts(null, { gnomon: { escalate: true, reasons: ["Asked."] } })[2]).toBe("flagged");
  });
});

describe("why a reviewer did not run", () => {
  it("takes the cell's few words from the daemon's reason, and none from a reviewer that ran", () => {
    const why = (checks: PlanChecks) => reviewPoll({ checks }).map((cell) => [cell.why ?? "", cell.whyDetail ?? ""]);
    expect(
      why({
        critic: critic("SKIPPED", { ran: false, skipped: "low_risk_heuristic" }),
        worldModel: { enabled: false },
        gnomon: gnomon({ state: "cold" }),
      }),
    ).toEqual([
      ["Not needed", "low risk"],
      ["Off", ""],
      ["Not loaded", ""],
    ]);
    expect(why({ critic: critic("SKIPPED", { ran: false, skipped: "no_destructive_authority" }) })[0]).toEqual([
      "Not needed",
      "nothing destructive",
    ]);
    // A skip reason the window does not know, or no payload at all: no words, so the cell says "Did not run".
    expect(why({ critic: critic("SKIPPED", { ran: false, skipped: "something_new" }) })[0]).toEqual(["", ""]);
    expect(why({})).toEqual([
      ["", ""],
      ["", ""],
      ["", ""],
    ]);
    const states: Array<[Partial<GnomonCheck>, string]> = [
      [{ state: "loading" }, "Loading"],
      [{ state: "disabled" }, "Not set up"],
      [{ state: "timed_out" }, "Timed out"],
      [{ state: "unavailable", reason: "Could not load: No module named 'torch'" }, "Not installed"],
      [{ state: "unavailable", reason: "Not enough graphics memory" }, "Not loaded"],
    ];
    for (const [state, word] of states) expect(why({ gnomon: gnomon(state) })[2][0]).toBe(word);
    // Ran: no reason words, whatever the verdict.
    expect(
      why({ critic: critic("APPROVE"), worldModel: world({}), gnomon: gnomon({}) })
        .flat()
        .join(""),
    ).toBe("");
  });

  it("marks a reviewer that failed to run, so the card does not read it as a quiet skip", () => {
    const cells = reviewPoll({ checks: { critic: critic("WARN", { ran: false }) } });
    expect(cells[0]).toMatchObject({ verdict: "did_not_run", why: "Could not run", failed: true });
    expect(reviewPoll({ checks: { worldModel: { enabled: false } } })[1].failed).toBeUndefined();
  });

  it("builds the line for a card where no reviewer ran only when a cell says why", () => {
    const skippedCritic = critic("SKIPPED", { ran: false, skipped: "low_risk_heuristic" });
    expect(notRunLine(reviewPoll({ checks: { critic: skippedCritic, worldModel: { enabled: false } } }))).toBe(
      "Scored low risk in code, so no safety review was needed; world model off; Gnomon did not run",
    );
    expect(notRunLine(reviewPoll({ checks: null }))).toBeNull();
    expect(notRunLine(reviewPoll({ checks: { critic: skippedCritic, worldModel: world({}) } }))).toBeNull();
  });
});

describe("summarisePoll", () => {
  it("counts only the reviewers that ran and names the worst answer", () => {
    const all = reviewPoll({
      checks: { critic: critic("BLOCK"), worldModel: world({ raised: true }), gnomon: gnomon({}) },
    });
    expect(summarisePoll(all)).toEqual({ ran: 3, raised: 2, worst: "stopped" });

    const two = reviewPoll({ checks: { critic: critic("APPROVE"), worldModel: world({}) } });
    expect(summarisePoll(two)).toEqual({ ran: 2, raised: 0, worst: "clear" });

    expect(summarisePoll(reviewPoll({ checks: null }))).toEqual({ ran: 0, raised: 0, worst: "did_not_run" });
  });
});
