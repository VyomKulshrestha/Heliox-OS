import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  config: {} as Record<string, unknown>,
  counts: undefined as unknown,
  sent: [] as unknown[],
}));

vi.mock("../api/daemon", () => ({
  call: vi.fn(async (method: string, params: unknown) => {
    if (method === "update_config") {
      mocks.sent.push(params);
      return { status: "ok" };
    }
    if (method === "get_config") return mocks.config;
    if (method === "question_counts") return { status: "ok", question_counts: mocks.counts };
    return { status: "ok" };
  }),
  onNotification: vi.fn(),
  offNotification: vi.fn(),
}));

import { settings } from "../stores/settings";
import AskWhenUnsure from "./AskWhenUnsure.svelte";

describe("Ask when unsure", () => {
  beforeEach(() => {
    mocks.sent.length = 0;
    mocks.counts = undefined;
  });
  afterEach(cleanup);

  it("is on by default and turns off with one press, saved under conversation", async () => {
    mocks.config = { conversation: {} };
    await settings.reloadFromDaemon();
    render(AskWhenUnsure);
    const toggle = screen.getByRole("button", { name: "Ask when unsure" });
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    await fireEvent.click(toggle);
    await waitFor(() => expect(mocks.sent).toEqual([{ section: "conversation", values: { ask_when_unsure: false } }]));
  });

  it("shows how often it asked and how the questions ended", async () => {
    mocks.config = { conversation: { ask_when_unsure: false } };
    mocks.counts = {
      since: "2026-05-20",
      plans: 40,
      asked: 3,
      answered: 2,
      dropped: 0,
      moved_on: 1,
      unanswered: 0,
    };
    await settings.reloadFromDaemon();
    render(AskWhenUnsure);
    expect(screen.getByRole("button", { name: "Ask when unsure" }).getAttribute("aria-pressed")).toBe("false");
    expect(await screen.findByText(/questions asked 3, plans made 40\. Answered: 2\./)).toBeTruthy();
  });
});
