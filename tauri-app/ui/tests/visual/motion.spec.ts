/**
 * At rest nothing moves: with the chat open and nothing happening, no animation frame is requested and no CSS
 * animation is running. While a task runs the background and the titlebar mark move; when it ends they settle and
 * stop by themselves. With reduced motion nothing requests a frame at all.
 */

import { test, expect, type Page } from "@playwright/test";
import { gotoApp, clickTab, emitNotification } from "./helpers";

async function frameRequests(page: Page): Promise<number> {
  return page.evaluate(() => (window as any).__raf_requests__ as number);
}

/** Running CSS animations: keyframe loops and one-shot keyframes, not transitions (a header reading that changes eases
 * to its new value, and that is a caused change, not motion at rest). */
async function runningAnimations(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    document
      .getAnimations()
      .filter((animation) => animation.playState === "running" && !(animation instanceof CSSTransition))
      .map((animation) => {
        const target = (animation.effect as KeyframeEffect | null)?.target as Element | null;
        return `${(animation as CSSAnimation).animationName ?? "animation"} on ${target?.className ?? "?"}`;
      }),
  );
}

test.describe("Motion at rest", () => {
  test("the idle chat requests no frame and runs no animation", async ({ page }) => {
    await gotoApp(page, { liveFrames: true });
    await clickTab(page, "Command");
    await expect(page.locator(".empty-state")).toBeVisible();
    await page.waitForTimeout(1500); // start-up work settles

    const before = await frameRequests(page);
    await page.waitForTimeout(2000);
    expect(await frameRequests(page)).toBe(before);
    expect(await runningAnimations(page)).toEqual([]);
    await expect(page.locator('[data-testid="presence-line"]')).toHaveAttribute("data-state", "idle");
  });

  test("a running task moves the window, and it settles and stops when the task ends", async ({ page }) => {
    await gotoApp(page, { liveFrames: true });
    await clickTab(page, "Command");
    await page.fill(".command-input textarea", "Tidy the invented project folder");
    await page.keyboard.press("Enter");
    await expect(page.locator('[data-testid="presence-line"]')).toHaveAttribute("data-state", "working");

    const start = await frameRequests(page);
    await page.waitForTimeout(500);
    expect(await frameRequests(page)).toBeGreaterThan(start);

    await page.evaluate(() => {
      const ws = (window as any).__mock_ws__;
      const lastSend = (window as any).__last_ws_send__;
      ws.onmessage({
        data: JSON.stringify({
          jsonrpc: "2.0",
          id: lastSend?.id ?? 1,
          result: { status: "error", message: "Stopped." },
        }),
      });
    });
    await expect(page.locator('[data-testid="presence-line"]')).toHaveAttribute("data-state", "idle");
    await page.waitForTimeout(1500); // the background eases out over about half a second, the error burst ends
    const settled = await frameRequests(page);
    await page.waitForTimeout(1000);
    expect(await frameRequests(page)).toBe(settled);
  });

  test("an open approval runs no animation once it has arrived", async ({ page }) => {
    await gotoApp(page, { liveFrames: true });
    await clickTab(page, "Command");
    await emitNotification(page, "confirm_required", {
      plan_id: "rest-plan",
      reason: "The copy may not fit on the backup drive.",
      actions: [
        {
          index: 0,
          action_type: "file_copy",
          target: "D:\\Backups\\demo-project",
          parameters: {},
          destructive: false,
          irreversible: false,
          requires_root: false,
        },
      ],
    });
    await expect(page.locator(".confirm-dialog")).toBeVisible();
    await page.waitForTimeout(1500);
    expect(await runningAnimations(page)).toEqual([]);
    const before = await frameRequests(page);
    await page.waitForTimeout(1000);
    expect(await frameRequests(page)).toBe(before);
  });
});

test.describe("Motion with reduced motion", () => {
  test("a running task requests no frame and the presence line still says working", async ({ page }) => {
    // Emulated on the page: the reducedMotion context option did not reach the page in this suite's set-up.
    await page.emulateMedia({ reducedMotion: "reduce" });
    await gotoApp(page, { liveFrames: true });
    await clickTab(page, "Command");
    await page.waitForTimeout(1000);
    const before = await frameRequests(page);
    await page.fill(".command-input textarea", "Tidy the invented project folder");
    await page.keyboard.press("Enter");
    await expect(page.locator('[data-testid="presence-line"]')).toHaveAttribute("data-state", "working");
    await page.waitForTimeout(1000);
    expect(await frameRequests(page)).toBe(before);
  });
});
