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
  });

  it("says which reviewers did not run, with their reason in the title, and counts only those that ran", () => {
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
      ["Safety review", "Did not run"],
      ["World model", "Clear"],
      ["Gnomon", "Did not run"],
    ]);
    const first = container.querySelector<HTMLElement>('[data-testid="review-poll"] li');
    expect(first?.title).toBe("Did not run, this plan scored low risk.");
    expect(screen.getByText("1 of 1 that ran are clear")).toBeTruthy();
    expect(container.querySelector(".review-icon")?.classList.contains("clear")).toBe(true);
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
