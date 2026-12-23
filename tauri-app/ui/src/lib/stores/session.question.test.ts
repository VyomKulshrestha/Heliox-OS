import { get, writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";

type NotificationHandler = (method: string, params: unknown) => void;
let notify: NotificationHandler | null = null;
let connection: ((connected: boolean) => void) | null = null;

const daemonMocks = vi.hoisted(() => ({ call: vi.fn() }));

vi.mock("../api/daemon", () => ({
  call: daemonMocks.call,
  connect: vi.fn().mockResolvedValue(true),
  isConnected: vi.fn(() => true),
  onConnectionState: (handler: (connected: boolean) => void) => {
    connection = handler;
  },
  onNotification: (handler: NotificationHandler) => {
    notify = handler;
  },
}));
vi.mock("./settings", () => ({ settings: writable({ model: { cloud_model: "ollama" } }) }));
vi.mock("./companion", () => ({ companion: { speak: vi.fn() } }));
vi.mock("@tauri-apps/plugin-notification", () => ({
  isPermissionGranted: vi.fn().mockResolvedValue(false),
  requestPermission: vi.fn().mockResolvedValue("denied"),
  sendNotification: vi.fn(),
}));

const ASKED = {
  id: "q1",
  text: "Which report do you mean, report-march.docx or report-april.docx?",
  request: "Delete the report",
  candidates: [
    { index: 0, label: "report-march.docx", detail: "in Documents" },
    { index: 1, label: "report-april.docx", detail: "in Documents" },
  ],
  seconds_left: 300,
};

describe("the question Heliox waits on", () => {
  beforeEach(() => {
    localStorage.clear();
    notify = connection = null;
    daemonMocks.call.mockReset();
    daemonMocks.call.mockResolvedValue({ status: "success", message: "Deleted report-april.docx." });
    vi.resetModules();
  });

  it("is kept until the daemon closes that question, and a message with the close is shown", async () => {
    const { session } = await import("./session");
    notify!("question_asked", ASKED);
    expect(get(session).question?.candidates.map((choice) => choice.label)).toEqual([
      "report-march.docx",
      "report-april.docx",
    ]);
    notify!("question_closed", { id: "another", reason: "answered" });
    expect(get(session).question?.id).toBe("q1");
    const message = "I got no answer about which report you meant, so nothing was done.";
    notify!("question_closed", { id: "q1", reason: "unanswered", message });
    expect(get(session).question).toBeNull();
    expect(get(session).messages.at(-1)?.text).toBe(message);
  });

  it("sends a pressed choice as the answer, by its number", async () => {
    const { session } = await import("./session");
    notify!("question_asked", ASKED);
    await session.answerQuestion(get(session).question!.candidates[1]);
    expect(daemonMocks.call).toHaveBeenCalledWith(
      "execute",
      expect.objectContaining({ input: "report-april.docx", question_id: "q1", choice: 1 }),
    );
    expect(get(session).messages.map((message) => message.text)).toEqual([
      "report-april.docx",
      "Deleted report-april.docx.",
    ]);
  });

  it("goes when the connection is lost and comes back when the daemon sends it again", async () => {
    const { session } = await import("./session");
    notify!("question_asked", ASKED);
    connection!(false);
    expect(get(session).question).toBeNull();
    connection!(true);
    notify!("question_asked", { ...ASKED, seconds_left: 120 });
    expect(get(session).question?.id).toBe("q1");
  });
});
