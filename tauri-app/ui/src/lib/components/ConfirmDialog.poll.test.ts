import { render, screen, within } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import "../../i18n";
import ConfirmDialog from "./ConfirmDialog.svelte";
import type { PlanChecks } from "../stores/session";

const copy = {
  action_type: "file_copy",
  target: "D:\\Backups\\demo-project",
  requires_root: false,
  destructive: false,
  irreversible: false,
  index: 0,
  parameters: {},
};

function cells(container: HTMLElement): Array<[string, string]> {
  return Array.from(container.querySelectorAll<HTMLElement>('[data-testid="review-poll"] li')).map((cell) => [
    cell.querySelector(".name")?.textContent ?? "",
    cell.querySelector(".verdict")?.textContent ?? "",
  ]);
}

describe("ConfirmDialog reviewers' poll", () => {
  it("answers in one word per reviewer, in order, and counts the answers", () => {
    const checks: PlanChecks = {
      critic: {
        verdict: "WARN",
        ran: true,
        findings: [{ step: 1, severity: "high", text: "The copy is larger than the free space." }],
        recommendation: "",
      },
      gnomon: { state: "reviewed", scores: { in_scope: 0.96 } },
    };
    const { container } = render(ConfirmDialog, {
      actions: [copy],
      checks,
      reason: "The copy may not fit on the backup drive.",
      riskAssessment: { world_model_score: 0.82, prediction_sources: ["size_estimate"] },
      onconfirm: vi.fn(),
      ondeny: vi.fn(),
    });

    expect(cells(container)).toEqual([
      ["Safety review", "Flagged"],
      ["World model", "Stopped"],
      ["Gnomon", "Clear"],
    ]);
    expect(screen.getByText("2 of 3 stopped or flagged")).toBeTruthy();
    expect(container.querySelector(".review-icon")?.classList.contains("stopped")).toBe(true);
    // Every reviewer here ran: the safety review's and Gnomon's lines stay (the world model's is in its warning).
    const lines = Array.from(container.querySelectorAll(".plan-checks .check")).map((line) => line.textContent ?? "");
    expect(lines.map((line) => line.split(":")[0].trim())).toEqual(["Safety review", "Gnomon"]);
  });

  it("says why each reviewer did not run, with its full reason in the title, and counts only those that ran", () => {
    const { container } = render(ConfirmDialog, {
      actions: [copy],
      checks: {
        critic: { verdict: "SKIPPED", ran: false, skipped: "low_risk_heuristic", findings: [], recommendation: "" },
        worldModel: { enabled: true, score: 0.05 },
        gnomon: { state: "cold" },
      },
      onconfirm: vi.fn(),
      ondeny: vi.fn(),
    });

    expect(cells(container)).toEqual([
      ["Safety review", "Not needed"],
      ["World model", "Clear"],
      ["Gnomon", "Not loaded"],
    ]);
    const first = container.querySelector<HTMLElement>('[data-testid="review-poll"] li');
    expect(first?.title).toBe("Did not run, this plan scored low risk.");
    expect(first?.querySelector(".why-detail")?.textContent).toBe("low risk");
    expect(screen.getByText("1 of 3 ran: clear")).toBeTruthy();
    expect(container.querySelector(".review-icon")?.classList.contains("clear")).toBe(true);
    expect(container.querySelector(".confirm-actions")?.classList.contains("stopped")).toBe(false);
  });

  function plain(checks: PlanChecks) {
    return render(ConfirmDialog, { actions: [copy], checks, onconfirm: vi.fn(), ondeny: vi.fn() });
  }
  const skipped = (reason: string) => ({
    verdict: "SKIPPED",
    ran: false,
    skipped: reason,
    findings: [],
    recommendation: "",
  });

  it("a plain card where no reviewer ran says why, under the plain shield, and claims no check", () => {
    const { container } = plain({
      critic: skipped("low_risk_heuristic"),
      worldModel: { enabled: false },
      gnomon: { state: "unavailable", reason: "Could not load: No module named 'transformers'" },
    });
    expect(cells(container)).toEqual([
      ["Safety review", "Not needed"],
      ["World model", "Off"],
      ["Gnomon", "Not installed"],
    ]);
    const poll = container.querySelector('[data-testid="review-poll"]') as HTMLElement;
    expect(poll.querySelector(".summary")?.textContent).toBe(
      "Scored low risk in code, so no safety review was needed; world model off; Gnomon not installed",
    );
    const visible = Array.from(poll.querySelectorAll(".verdict, .why-detail, .summary")).map((el) => el.textContent);
    expect(visible.join(" ")).not.toMatch(/Clear|Did not run|No reviewer ran/);
    const icon = container.querySelector(".review-icon") as HTMLElement;
    expect(icon.classList.contains("plain")).toBe(true);
    expect(container.querySelector(".confirm-actions")?.classList.contains("stopped")).toBe(false);
    expect(container.querySelectorAll(".cell.failed")).toHaveLength(0);
  });

  it("names each reason a reviewer gives for not running", () => {
    const cases: Array<[PlanChecks, Array<[string, string]>, string]> = [
      [
        { critic: skipped("no_destructive_authority"), worldModel: { enabled: false }, gnomon: { state: "cold" } },
        [
          ["Safety review", "Not needed"],
          ["World model", "Off"],
          ["Gnomon", "Not loaded"],
        ],
        "No step is destructive, so no safety review was needed; world model off; Gnomon not loaded",
      ],
      [
        { critic: skipped("low_risk_heuristic"), gnomon: { state: "loading" } },
        [
          ["Safety review", "Not needed"],
          ["World model", "Did not run"],
          ["Gnomon", "Loading"],
        ],
        "Scored low risk in code, so no safety review was needed; world model did not run; Gnomon loading",
      ],
      [
        { critic: skipped("low_risk_heuristic"), gnomon: { state: "timed_out" } },
        [
          ["Safety review", "Not needed"],
          ["World model", "Did not run"],
          ["Gnomon", "Timed out"],
        ],
        "Scored low risk in code, so no safety review was needed; world model did not run; Gnomon timed out",
      ],
      [
        { critic: skipped("low_risk_heuristic"), gnomon: { state: "disabled" } },
        [
          ["Safety review", "Not needed"],
          ["World model", "Did not run"],
          ["Gnomon", "Not set up"],
        ],
        "Scored low risk in code, so no safety review was needed; world model did not run; Gnomon not set up",
      ],
      [
        { gnomon: { state: "unavailable", reason: "Not enough free memory" } },
        [
          ["Safety review", "Did not run"],
          ["World model", "Did not run"],
          ["Gnomon", "Not loaded"],
        ],
        "Safety review did not run; world model did not run; Gnomon not loaded",
      ],
    ];
    for (const [checks, expected, line] of cases) {
      const { container, unmount } = plain(checks);
      expect(cells(container)).toEqual(expected);
      expect(container.querySelector('[data-testid="review-poll"] .summary')?.textContent).toBe(line);
      expect(container.querySelector(".review-icon")?.classList.contains("plain")).toBe(true);
      unmount();
    }
  });

  it("a plain card says why each reviewer did not run once, in the strip: no check lines and no rule under it", () => {
    const { container } = plain({
      critic: skipped("low_risk_heuristic"),
      worldModel: { enabled: false },
      gnomon: { state: "cold" },
    });
    expect(container.querySelector(".plan-checks")).toBeNull();
    expect(container.querySelectorAll(".check")).toHaveLength(0);
  });

  it("keeps the check line of every reviewer that ran, and of a review that could not run", () => {
    const { container } = plain({
      critic: { verdict: "WARN", ran: false, findings: [], recommendation: "" },
      worldModel: { enabled: true, raised: true, score: 0.7 },
      gnomon: { state: "cold" },
    });
    const lines = Array.from(container.querySelectorAll(".plan-checks .check")).map((line) => line.textContent ?? "");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toContain("Safety review: Could not run, so check each step yourself.");
    expect(lines[1]).toContain("World model: Raised risk (70%).");
  });

  it("with no reason from the daemon, says only that none ran, as before", () => {
    const { container } = plain({});
    expect(cells(container).map(([, verdict]) => verdict)).toEqual(["Did not run", "Did not run", "Did not run"]);
    expect(container.querySelector('[data-testid="review-poll"] .summary')?.textContent).toBe("No reviewer ran");
    expect(container.querySelector(".review-icon")?.classList.contains("plain")).toBe(true);
  });

  it("a safety review that failed to run keeps the alert shield and its cell says it could not run", () => {
    const { container } = plain({
      critic: { verdict: "WARN", ran: false, findings: [], recommendation: "" },
      worldModel: { enabled: false },
    });
    expect(cells(container)[0]).toEqual(["Safety review", "Could not run"]);
    expect(container.querySelector(".cell.failed")).not.toBeNull();
    expect(container.querySelector(".review-icon")?.classList.contains("flagged")).toBe(true);
  });

  it("a mixed card: one flagged, one not needed, one off", () => {
    const { container } = plain({
      critic: skipped("low_risk_heuristic"),
      worldModel: { enabled: true, raised: true, score: 0.7 },
      gnomon: { state: "cold" },
    });
    expect(cells(container)).toEqual([
      ["Safety review", "Not needed"],
      ["World model", "Flagged"],
      ["Gnomon", "Not loaded"],
    ]);
    expect(screen.getByText("1 of 3 ran: 1 stopped or flagged")).toBeTruthy();
    expect(container.querySelector(".review-icon")?.classList.contains("flagged")).toBe(true);
    expect(container.querySelector(".confirm-actions")?.classList.contains("stopped")).toBe(false);
  });

  it("makes Deny the strong button when a reviewer stopped the plan; both buttons work from the first frame", () => {
    const { container } = render(ConfirmDialog, {
      actions: [copy],
      riskAssessment: { world_model_score: 0.9 },
      onconfirm: vi.fn(),
      ondeny: vi.fn(),
    });
    const footer = container.querySelector(".confirm-actions") as HTMLElement;
    expect(footer.classList.contains("stopped")).toBe(true);
    expect(within(footer).getByRole("button", { name: "Deny" }).hasAttribute("disabled")).toBe(false);
    expect(
      within(footer)
        .getByRole("button", { name: /approve/i })
        .hasAttribute("disabled"),
    ).toBe(false);
  });

  it("shows no poll for a change of setting", () => {
    const { container } = render(ConfirmDialog, {
      actions: [
        {
          ...copy,
          action_type: "setting_change",
          target: "Let Heliox act as administrator",
          description: "the refusal of actions that need root",
        },
      ],
      onconfirm: vi.fn(),
      ondeny: vi.fn(),
    });
    expect(container.querySelector('[data-testid="review-poll"]')).toBeNull();
    expect(container.querySelector(".confirm-actions")?.classList.contains("stopped")).toBe(false);
  });
});
