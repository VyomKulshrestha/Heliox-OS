import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { tick } from "svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";

// Speech recognition that stopped: the voice bar and Settings, Voice say it in one sentence, keep the reason behind a
// detail line, and offer the only thing that starts it again.

type Handler = (method: string, params: unknown) => void;
const mocks = vi.hoisted(() => ({
  handlers: [] as Handler[],
  hears: { state: "on", reason: "" } as Record<string, unknown>,
  stats: {} as Record<string, unknown>,
  retry: async (): Promise<Record<string, unknown>> => ({
    status: "ok",
    message: "Starting speech recognition again.",
  }),
  calls: [] as string[],
}));

vi.mock("../api/daemon", () => ({
  call: async (method: string) => {
    mocks.calls.push(method);
    if (method === "health") return { ready: { hears: mocks.hears } };
    if (method === "voice_listener_stats") return { running: true, ...mocks.stats };
    if (method === "voice_recogniser_retry") return mocks.retry();
    return { status: "ok" };
  },
  onNotification: (handler: Handler) => mocks.handlers.push(handler),
  offNotification: vi.fn(),
}));
vi.mock("../stores/session", () => ({ session: writable({ loading: false, daemonConnected: false }) }));
vi.mock("../stores/companion", () => ({
  companion: { subscribe: writable({}).subscribe, humanSpeechStarted: vi.fn(), humanSpeechEnded: vi.fn() },
}));
vi.mock("../stores/multimodal", () => ({ multimodal: writable({}) }));
vi.mock("./AudioVisualizer.svelte", async () => ({ default: (await import("./WidgetCard.svelte")).default }));

import RecogniserStoppedRow from "./RecogniserStoppedRow.svelte";
import VoiceControl from "./VoiceControl.svelte";

const MESSAGE = "Speech recognition stopped working on this computer, so I can't hear you. Typing still works.";
const TOLD = {
  message: MESSAGE,
  detail: "The part of Heliox that recognises speech ended with an access violation (0xC0000005).",
  advice: "What to try: restart the computer, then choose Try again.",
};
const READY = "Getting ready to listen…";

function emit(params: Record<string, unknown>) {
  mocks.handlers.forEach((handler) => handler("voice_status", params));
}

/** The daemon's stop: its event, and the same answer from health when the bar asks. */
function stop() {
  mocks.hears = { state: "fault", reason: MESSAGE, recogniser: { stopped: true, ...TOLD } };
  emit({ status: "recogniser_stopped", ...TOLD, new: true });
}

/** The bar, open and past its first look at the daemon's readiness. */
async function opened() {
  render(VoiceControl);
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("speech recognition that stopped", () => {
  beforeEach(() => {
    mocks.handlers.length = 0;
    mocks.calls.length = 0;
    mocks.hears = { state: "on", reason: "" };
    mocks.stats = { recogniser: { stopped: false } };
    mocks.retry = async () => ({ status: "ok", message: "Starting speech recognition again." });
  });

  it("the voice bar says it once, with the reason behind a detail line, instead of getting ready", async () => {
    await opened();
    emit({ status: "hearing_loading", message: READY });
    stop();
    await tick();
    expect(screen.getAllByText(MESSAGE)).toHaveLength(1);
    expect(screen.queryByText(READY)).toBeNull();
    expect(screen.getByText(TOLD.detail).closest("details")?.open).toBe(false);
    expect(screen.getByText(TOLD.advice)).toBeTruthy();
  });

  it("Try again asks the daemon, and the bar follows what it says", async () => {
    await opened();
    stop();
    await tick();
    await fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("Starting speech recognition again.")).toBeTruthy());
    expect(mocks.calls.filter((method) => method === "voice_recogniser_retry")).toHaveLength(1);
    mocks.hears = { state: "loading", reason: READY };
    emit({ status: "hearing_loading", message: READY });
    await tick();
    expect(screen.queryByText(MESSAGE)).toBeNull();
    expect(screen.getByText(READY)).toBeTruthy();
  });

  it("says so when the daemon does not answer", async () => {
    mocks.retry = async () => {
      throw new Error("closed");
    };
    await opened();
    stop();
    await tick();
    await fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("Heliox did not answer. Try again in a moment.")).toBeTruthy());
  });

  it("a window opened later reads it from the daemon's readiness", async () => {
    mocks.hears = { state: "fault", reason: MESSAGE, recogniser: { stopped: true, ...TOLD } };
    render(VoiceControl);
    await waitFor(() => expect(screen.getAllByText(MESSAGE)).toHaveLength(1));
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("Settings shows it while it lasts and nothing otherwise", async () => {
    render(RecogniserStoppedRow);
    await tick();
    expect(screen.queryByTestId("recogniser-stopped")).toBeNull();
    stop();
    await tick();
    expect(screen.getByText(MESSAGE)).toBeTruthy();
    emit({ status: "hearing_ready" });
    await tick();
    expect(screen.queryByText(MESSAGE)).toBeNull();
  });

  it("Settings reads a stop that came before it was opened, listening or not", async () => {
    mocks.stats = { running: false, recogniser: { stopped: true, ...TOLD } };
    render(RecogniserStoppedRow);
    await waitFor(() => expect(screen.getByText(MESSAGE)).toBeTruthy());
  });
});
