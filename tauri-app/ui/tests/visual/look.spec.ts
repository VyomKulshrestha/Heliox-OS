/**
 * Visual regression tests in the dark theme, the window's default: the approval card with the reviewers' poll, a
 * verified result, the undo counts card and the Brain section in Settings. Each scenario also runs with reduced
 * motion, where everything must be in its final state on the first frame. All data is invented.
 */

import { test, expect } from "@playwright/test";
import { gotoApp, clickTab, freezeAnimations } from "./helpers";
import { openPlainApproval, openStoppedApproval, seedFinishedTask, seedUndoWithSomethingLeft } from "./lookScenes";

for (const motion of ["normal", "reduce"] as const) {
  test.describe(`Dark theme (${motion} motion)`, () => {
    const suffix = motion === "reduce" ? "-reduced" : "";

    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ colorScheme: "dark", reducedMotion: motion === "reduce" ? "reduce" : "no-preference" });
      await gotoApp(page, { connected: true });
      await expect(page.locator("html")).not.toHaveClass(/light-mode/);
      await expect(page.locator(".service-strip")).not.toContainText("Daemon unavailable");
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

    test("an everyday approval says why no reviewer ran, without alarm", async ({ page }) => {
      await clickTab(page, "Command");
      if (motion === "normal") await freezeAnimations(page);
      await openPlainApproval(page);

      const dialog = page.locator(".confirm-dialog");
      await expect(dialog).toBeVisible();
      const poll = dialog.locator('[data-testid="review-poll"]');
      await expect(poll.locator("li .verdict")).toHaveText(["Not needed", "Off", "Not loaded"]);
      await expect(poll.locator(".summary")).toHaveText(
        "Scored low risk in code, so no safety review was needed; world model off; Gnomon not loaded",
      );
      await expect(dialog.locator(".review-icon")).toHaveClass(/plain/);
      await expect(dialog.locator(".plan-checks")).toHaveCount(0);
      await expect(dialog.locator(".step-says")).toHaveText([
        "Copy invoice-0412.pdf into Invoices (84 KB).",
        "Copy invoice-0413.pdf into Invoices (91 KB).",
      ]);
      await expect(dialog.locator(".confirm-actions")).not.toHaveClass(/stopped/);
      await expect(dialog).toHaveScreenshot(`approval-plain-dark${suffix}.png`);
    });

    test("a verified result and the undo's counts read as two clear marks", async ({ page }) => {
      await seedFinishedTask(page);
      await clickTab(page, "Command");
      if (motion === "normal") await freezeAnimations(page);

      const result = page.locator(".result-msg");
      await expect(result).toHaveClass(/verified/);
      await expect(result.locator('[data-testid="verification-mark"]')).toHaveText("Verified");
      await expect(result.locator(".task-note.undone")).toBeVisible();
      await expect(result).toHaveScreenshot(`result-verified-dark${suffix}.png`);

      const undo = page.locator('[data-testid="undo-counts"]');
      await expect(undo).toContainText("60 of 60");
      await expect(undo).toContainText("changes put back");
      await expect(undo.locator(".undo-segment")).toHaveCount(1);
      await expect(undo).toHaveScreenshot(`undo-counts-dark${suffix}.png`);
    });

    test("an undo that left something says so on the card and in its bar", async ({ page }) => {
      await seedUndoWithSomethingLeft(page);
      await clickTab(page, "Command");
      if (motion === "normal") await freezeAnimations(page);

      const undo = page.locator('[data-testid="undo-counts"]');
      await expect(undo).toContainText("4 of 5");
      await expect(undo).toContainText("changes put back");
      await expect(undo.locator(".undo-segment")).toHaveCount(2);
      await expect(undo.locator(".undo-segment.stays")).toHaveCount(1);
      await expect(undo.locator(".undo-note")).toHaveText("1 could not be undone: launch-release.zip stays.");
      await expect(undo).toHaveScreenshot(`undo-left-dark${suffix}.png`);
    });

    test("the Brain section says what comes with the hardware", async ({ page }) => {
      await clickTab(page, "Settings");
      await freezeAnimations(page);
      const brain = page.getByTestId("brain-section");
      await brain.waitFor({ state: "attached", timeout: 15_000 }); // a late panel (LazyPanel)
      await brain.scrollIntoViewIfNeeded();
      await expect(brain.getByText("Comes with the hardware")).toBeVisible();
      await expect(brain.getByText("Illustration, not a reading")).toBeVisible();
      await expect(brain.locator("tbody tr")).toHaveCount(6);
      await expect(brain.locator(".neural-panel")).toHaveCount(0);
      // Still, whatever the motion setting: the traces are paused under freezeAnimations and with reduced motion.
      await expect(brain).toHaveScreenshot(`settings-brain-dark${suffix}.png`);
    });
  });
}
