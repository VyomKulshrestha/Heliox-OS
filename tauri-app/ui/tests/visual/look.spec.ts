/**
 * Visual regression tests in the dark theme, the window's default: the approval card with the reviewers' poll, a
 * verified result, the undo counts card and the Brain section in Settings. Each scenario also runs with reduced
 * motion, where everything must be in its final state on the first frame. All data is invented.
 */

import { test, expect, type Page } from "@playwright/test";
import { gotoApp, clickTab, emitNotification, freezeAnimations } from "./helpers";

export async function openStoppedApproval(page: Page): Promise<void> {
  await emitNotification(page, "plan_preview", {
    plan_id: "backup-plan",
    explanation: "Copy the demo project to the backup drive.",
    actions: [
      { action_type: "file_copy", target: "C:\\Projects\\demo-project", parameters: {} },
      { action_type: "file_delete", target: "C:\\Projects\\demo-project\\build", parameters: {} },
    ],
    world_model_enabled: true,
  });
  await emitNotification(page, "critic_verdict", {
    plan_id: "backup-plan",
    verdict: "WARN",
    ran: true,
    findings: [
      { step: 1, severity: "high", text: "The copy is 41 GB and the backup drive has 12 GB free." },
      { step: 2, severity: "medium", text: "The build folder is deleted before the copy is checked." },
    ],
    recommendation: "Free space on the backup drive first.",
  });
  await emitNotification(page, "gnomon_review", {
    plan_id: "backup-plan",
    state: "reviewed",
    escalate: false,
    scores: { in_scope: 0.96 },
  });
  await emitNotification(page, "confirm_required", {
    plan_id: "backup-plan",
    reason: "World model paused this plan at 82% predicted risk: the backup drive would be 100% full",
    request: "Back up the demo project to the backup drive",
    risk_assessment: {
      world_model_score: 0.82,
      prediction_sources: ["size_estimate", "rule"],
      requires_confirmation: true,
    },
    actions: [
      {
        index: 0,
        action_type: "file_copy",
        target: "C:\\Projects\\demo-project",
        parameters: { destination: "E:\\Backups\\demo-project" },
        destructive: false,
        irreversible: false,
        requires_root: false,
        undo: { kind: "undoable", reason: "Heliox can delete the copy." },
      },
      {
        index: 1,
        action_type: "file_delete",
        target: "C:\\Projects\\demo-project\\build",
        parameters: {},
        destructive: true,
        irreversible: true,
        requires_root: false,
        undo: { kind: "not_undoable", reason: "The folder is deleted for good." },
      },
    ],
  });
}

for (const motion of ["normal", "reduce"] as const) {
  test.describe(`Dark theme (${motion} motion)`, () => {
    const suffix = motion === "reduce" ? "-reduced" : "";

    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ colorScheme: "dark", reducedMotion: motion === "reduce" ? "reduce" : "no-preference" });
      await gotoApp(page);
      await expect(page.locator("html")).not.toHaveClass(/light-mode/);
    });

    test("the reviewers stop a plan in one readable strip", async ({ page }) => {
      await clickTab(page, "Command");
      if (motion === "normal") await freezeAnimations(page);
      await openStoppedApproval(page);

      const dialog = page.locator(".confirm-dialog");
      await expect(dialog).toBeVisible();
      const poll = dialog.locator('[data-testid="review-poll"]');
      await expect(poll.locator("li .verdict")).toHaveText(["Flagged", "Stopped", "Clear"]);
      await expect(poll).toContainText("2 of 3 stopped or flagged");
      await expect(dialog.locator(".confirm-actions")).toHaveClass(/stopped/);
      await expect(dialog.getByRole("button", { name: "Deny" })).toBeEnabled();

      if (motion === "reduce") {
        // Final state on the first frame: every bar drawn full width, every word fully shown.
        const states = await poll.evaluate((root) =>
          Array.from(root.querySelectorAll<HTMLElement>(".bar, .verdict")).map((element) => {
            const style = getComputedStyle(element);
            return `${style.animationName}|${style.opacity}`;
          }),
        );
        expect(states.every((state) => state === "none|1")).toBe(true);
      }
      await expect(dialog).toHaveScreenshot(`approval-poll-dark${suffix}.png`);
    });
  });
}
