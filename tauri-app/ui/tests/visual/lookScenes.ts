/**
 * Scenes for the dark-theme visual tests (look.spec.ts): an approval the reviewers stop, and a chat restored from
 * history with a verified result and the counts of its undo. All data is invented.
 */

import type { Page } from "@playwright/test";
import { emitNotification } from "./helpers";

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

/** An everyday approval no reviewer looked at, each for a stated reason: scored low risk, world model off, Gnomon not loaded. */
export async function openPlainApproval(page: Page): Promise<void> {
  await emitNotification(page, "plan_preview", {
    plan_id: "plain-plan",
    explanation: "Copy the two invoices into the shared folder.",
    actions: [
      { action_type: "file_copy", target: "C:\\Users\\demo\\Documents\\invoice-0412.pdf", parameters: {} },
      { action_type: "file_copy", target: "C:\\Users\\demo\\Documents\\invoice-0413.pdf", parameters: {} },
    ],
    world_model_enabled: false,
  });
  await emitNotification(page, "critic_verdict", {
    plan_id: "plain-plan",
    verdict: "SKIPPED",
    critic_skipped: "low_risk_heuristic",
  });
  await emitNotification(page, "gnomon_review", { plan_id: "plain-plan", state: "cold", reason: "" });
  const copy = (index: number, name: string, size: string) => ({
    index,
    action_type: "file_copy",
    target: `C:\\Users\\demo\\Documents\\${name}`,
    parameters: { destination: `S:\\Shared\\Invoices\\${name}` },
    destructive: false,
    irreversible: false,
    requires_root: false,
    undo: { kind: "undoable", reason: "Heliox can delete the copy." },
    says: `Copy ${name} into Invoices (${size}).`,
  });
  await emitNotification(page, "confirm_required", {
    plan_id: "plain-plan",
    reason: "Copying into a shared folder needs your approval.",
    request: "Put the two April invoices in the shared invoices folder",
    actions: [copy(0, "invoice-0412.pdf", "84 KB"), copy(1, "invoice-0413.pdf", "91 KB")],
  });
}

/** A chat restored from history: a verified result, then (unless `undone` is false) the undo and its counts. */
export async function seedFinishedTask(page: Page, options: { undone?: boolean } = {}): Promise<void> {
  const undone = options.undone ?? true;
  const at = 1716768000000;
  const all = [
    { type: "user", text: "Move the screenshots on the desktop into the archive folder", timestamp: at },
    {
      type: "result",
      text: "Moved 60 screenshots into **C:\\Archive\\Screens 2024**.",
      timestamp: at + 1,
      actionResults: [
        {
          action_type: "file_move",
          target: "C:\\Users\\demo\\Desktop\\*.png",
          success: true,
          output: "60 files moved.",
          error: null,
        },
      ],
      verification: { passed: true, details: ["VERIFIED: 60 files are in C:\\Archive\\Screens 2024"] },
      task: {
        receiptId: "rcpt-demo-1",
        undo: { taskKey: "task-demo-1", available: !undone, undoable: 60, notUndoable: 0, undone },
      },
    },
    { type: "user", text: "Undo that", timestamp: at + 2 },
    {
      type: "system",
      text: "Undid 60 changes.",
      timestamp: at + 3,
      undoCounts: { undone: 60, skipped: 0, failed: 0 },
    },
  ];
  const messages = undone ? all : all.slice(0, 2);
  await restoreChat(page, "Archive screenshots", messages);
}

/** A release job undone: two copies and two folder deletes put back, the zip a shell step made stays. */
export async function seedUndoWithSomethingLeft(page: Page): Promise<void> {
  const at = 1716768000000;
  await restoreChat(page, "Release bundle", [
    { type: "user", text: "Undo that", timestamp: at },
    {
      type: "system",
      text: "Undid 4 of 5 changes; 1 could not be undone: launch-release.zip stays.",
      timestamp: at + 1,
      undoCounts: { undone: 4, skipped: 0, failed: 0, notUndoable: 1, leftNames: ["launch-release.zip"] },
    },
  ]);
}

async function restoreChat(page: Page, title: string, messages: Array<Record<string, unknown>>): Promise<void> {
  await page.evaluate(
    ({ history, title }) => {
      const sessionId = "visual-look-session";
      const timestamp = (message: Record<string, unknown>) => Number(message.timestamp);
      localStorage.setItem(
        "heliox_chat_sessions_v1",
        JSON.stringify([
          {
            id: sessionId,
            title,
            createdAt: timestamp(history[0]),
            updatedAt: timestamp(history[history.length - 1]),
            messages: history,
            totalTokens: 0,
            estimatedCost: 0,
          },
        ]),
      );
      localStorage.setItem("heliox_active_chat_session", sessionId);
    },
    { history: messages, title },
  );
  await page.reload();
}
