import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  store: null as unknown as import("svelte/store").Writable<Record<string, unknown>>,
  sendCommand: vi.fn(),
  abort: vi.fn(async () => {}),
  cancelQueuedTask: vi.fn(),
  invoke: vi.fn(),
  dropped: null as null | ((event: { payload: string[] }) => Promise<void>),
}));

vi.mock("@tauri-apps/api/webview", () => ({
  getCurrentWebview: () => ({ onDragDropEvent: async () => () => {} }),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: async (_name: string, handler: (event: { payload: string[] }) => Promise<void>) => {
    mocks.dropped = handler;
    return () => {};
  },
}));
vi.mock("../stores/session", async () => {
  const { writable } = await import("svelte/store");
  mocks.store = writable({ loading: false, queuedTasks: [], activeSessionId: "chat-1" });
  return {
    session: {
      subscribe: mocks.store.subscribe,
      sendCommand: mocks.sendCommand,
      abort: mocks.abort,
      cancelQueuedTask: mocks.cancelQueuedTask,
    },
  };
});

import "../../i18n";
import { locale } from "svelte-i18n";
import en from "../../locales/en.json";
import hi from "../../locales/hi.json";
import CommandInput from "./CommandInput.svelte";

const KINDS = ["unsupported", "too_large", "too_slow", "locked", "damaged", "no_text", "unreadable"] as const;

describe("CommandInput", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    locale.set("en");
    mocks.dropped = null;
    mocks.store.set({ loading: false, queuedTasks: [], activeSessionId: "chat-1" });
  });

  it("sends on Enter, keeps Shift+Enter for a new line, and hides the counter for short text", async () => {
    render(CommandInput);
    const field = screen.getByRole("textbox", { name: "Tell Heliox what to do..." });

    await fireEvent.input(field, { target: { value: "open chrome" } });
    await fireEvent.keyDown(field, { key: "Enter", shiftKey: true });
    expect(mocks.sendCommand).not.toHaveBeenCalled();
    expect(screen.queryByText(/\/20000/)).toBeNull();

    await fireEvent.keyDown(field, { key: "Enter" });
    expect(mocks.sendCommand).toHaveBeenCalledWith("open chrome", [], "correct");
  });

  it("offers Stop while a task runs and stops it with Esc", async () => {
    render(CommandInput);
    expect(screen.queryByRole("button", { name: "Stop the running task" })).toBeNull();

    mocks.store.set({ loading: true, queuedTasks: [], activeSessionId: "chat-1" });
    await fireEvent.click(await screen.findByRole("button", { name: "Stop the running task" }));
    expect(mocks.abort).toHaveBeenCalledTimes(1);

    await fireEvent.keyDown(window, { key: "Escape" });
    expect(mocks.abort).toHaveBeenCalledTimes(2);
  });

  it("leaves Esc to an open dialog", async () => {
    mocks.store.set({ loading: true, queuedTasks: [], activeSessionId: "chat-1" });
    render(CommandInput);
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.appendChild(dialog);

    await fireEvent.keyDown(window, { key: "Escape" });
    expect(mocks.abort).not.toHaveBeenCalled();
    dialog.remove();
  });

  async function drop(...paths: string[]) {
    await waitFor(() => expect(mocks.dropped).not.toBeNull());
    await mocks.dropped!({ payload: paths });
  }

  it("says why a dropped file could not be read, by its name, in every language", async () => {
    for (const [language, words] of [
      ["en", en.chat],
      ["hi", hi.chat],
    ] as const) {
      locale.set(language);
      const { unmount } = render(CommandInput);
      for (const kind of KINDS) {
        mocks.invoke.mockRejectedValueOnce({ kind, detail: "" });
        await drop("C:\\Papers\\plan.docx");
        const sentence = words[`file_${kind}`].replace("{name}", "plan.docx");
        await waitFor(() => expect(screen.getAllByRole("alert").map((e) => e.textContent)).toEqual([sentence]));
      }
      unmount();
      mocks.dropped = null;
    }
  });

  it("says a PDF without text may be a scan", async () => {
    render(CommandInput);
    mocks.invoke.mockRejectedValueOnce({ kind: "no_text", detail: "" });
    await drop("C:\\Papers\\Letter.PDF");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Letter.PDF has no text Heliox can read here, so it was not attached. It may be a scan.",
    );
    expect(screen.queryByRole("button", { name: "Remove Letter.PDF" })).toBeNull();
  });

  it("attaches the documents that fit in one message and names the one that does not", async () => {
    render(CommandInput);
    const sizes = [300_000, 300_000, 200_000, 400_000, 50_000];
    for (const size of sizes) mocks.invoke.mockResolvedValueOnce("a".repeat(size));
    await drop("/1.txt", "/2.txt", "/3.txt", "/4.txt", "/5.txt");

    expect((await screen.findAllByRole("alert")).map((e) => e.textContent)).toEqual([
      "4.txt was left out because this message is full. Send this one first, then drop the file again.",
    ]);
    await fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const sent = mocks.sendCommand.mock.calls[0][1] as { name: string }[];
    expect(sent.map((file) => file.name)).toEqual(["1.txt", "2.txt", "3.txt", "5.txt"]);
  });

  it("counts the room by what is sent, so one document that cannot fit alone is too large", async () => {
    render(CommandInput);
    mocks.invoke.mockResolvedValueOnce("\\".repeat(490_000));
    await drop("/slashes.txt");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "slashes.txt is too large to read here. Try a shorter document or part of it.",
    );
  });

  it("keeps the files that could be read, and a failure it does not know is still said", async () => {
    render(CommandInput);
    mocks.invoke.mockRejectedValueOnce("no such command").mockResolvedValueOnce("the text");
    await drop("/home/sam/a.pdf", "/home/sam/b.txt");

    expect((await screen.findByRole("alert")).textContent).toBe("Heliox couldn't open a.pdf.");
    expect(await screen.findByRole("button", { name: "Remove b.txt" })).toBeTruthy();

    await fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(mocks.sendCommand).toHaveBeenCalledWith(
      "",
      [{ name: "b.txt", type: "file", content: "the text" }],
      "correct",
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });
});
