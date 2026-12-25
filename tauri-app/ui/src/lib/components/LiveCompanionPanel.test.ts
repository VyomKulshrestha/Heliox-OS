import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";

const mocks = vi.hoisted(() => ({
  call: vi.fn(),
  updateSectionDetailed: vi.fn(),
  update: (_: (value: any) => any): void => {},
}));

vi.mock("../api/daemon", () => ({ call: mocks.call }));
vi.mock("../stores/settings", () => {
  const store = writable({
    live: {
      enabled: true,
      level: "balanced",
      read_focused_text: true,
      ocr_fallback: false,
      listen_to_speech: true,
      personal_timing: true,
      muted_kinds: [],
    },
  });
  mocks.update = (change) => store.update(change);
  return { settings: { subscribe: store.subscribe, updateSectionDetailed: mocks.updateSectionDetailed } };
});

import LiveCompanionPanel from "./LiveCompanionPanel.svelte";

const learned = {
  mid_sentence_seconds: 3.1,
  boundary_seconds: 1.2,
  default_seconds: 1.2,
  learned_from: 42,
  cut_offs: 2,
  well_timed: 9,
};

describe("LiveCompanionPanel timing", () => {
  beforeEach(() => {
    mocks.call.mockReset();
    mocks.updateSectionDetailed.mockReset();
    mocks.updateSectionDetailed.mockResolvedValue({ ok: true, message: "" });
  });

  it("says what it learned about the person's pauses and can start over", async () => {
    mocks.call.mockImplementation(async (method: string) =>
      method === "live_status"
        ? { status: "ok", kinds: [], timing: learned }
        : { status: "ok", timing: { ...learned, mid_sentence_seconds: 1.2, learned_from: 0, cut_offs: 0 } },
    );
    render(LiveCompanionPanel);
    const note = await screen.findByTestId("live-timing");
    expect(note.textContent).toContain("Mid-sentence it now waits 3.1 s before speaking up, learned from 42 pauses.");
    expect(note.textContent).toContain("It cut in on you 2 times and waits longer since.");

    await fireEvent.click(screen.getByRole("button", { name: "Start over" }));
    expect(mocks.call).toHaveBeenCalledWith("live_set", { reset_timing: true });
    await waitFor(() => expect(note.textContent).toContain("Still learning how you type."));
  });

  it("turns the learning off through the live settings", async () => {
    mocks.call.mockResolvedValue({ status: "ok", kinds: [], timing: learned });
    render(LiveCompanionPanel);
    await fireEvent.click(screen.getByRole("checkbox", { name: /pause in the middle of a sentence/ }));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { personal_timing: false });
  });

  it("puts a capture back when the person does not approve turning it on, with no error", async () => {
    mocks.call.mockResolvedValue({ status: "ok", kinds: [], timing: learned });
    mocks.updateSectionDetailed.mockResolvedValue({ ok: false, cancelled: true, message: "Not changed." });
    render(LiveCompanionPanel);
    const box = screen.getByRole("checkbox", { name: /Read the screen when no text field/ }) as HTMLInputElement;
    expect(box.checked).toBe(false);

    await fireEvent.click(box);

    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { ocr_fallback: true });
    expect((await screen.findByRole("status")).textContent?.trim()).toBe("Not changed.");
    expect(box.checked).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("turns reading the typed field off directly", async () => {
    mocks.call.mockResolvedValue({ status: "ok", kinds: [], timing: learned });
    render(LiveCompanionPanel);
    const box = screen.getByRole("checkbox", { name: /The text field you're typing in/ }) as HTMLInputElement;

    await fireEvent.click(box);

    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { read_focused_text: false });
    await waitFor(() => expect(box.checked).toBe(false));
    expect(screen.queryByText("Not changed.")).toBeNull();
  });

  it("says how many catch-pack rules passed the precision check and why one was held back", async () => {
    mocks.call.mockResolvedValue({
      status: "ok",
      kinds: [{ kind: "community_catch", label: "Catches from catch packs" }],
      timing: learned,
      catches: {
        rules: 15,
        held_back: 1,
        packs: [
          { name: "writing-idioms", ok: true, problems: [], admitted: 10, held_back: [] },
          {
            name: "mine",
            ok: false,
            problems: [],
            admitted: 0,
            held_back: [{ id: "too-eager", problems: ["fires on 3 ordinary line(s)"] }],
          },
        ],
      },
    });
    render(LiveCompanionPanel);
    const packs = await screen.findByTestId("live-catch-packs");
    expect(packs.textContent).toContain("15 rules from 2 catch packs passed the precision check; 1 held back.");
    expect(packs.textContent).toContain("Held back: mine, too-eager: fires on 3 ordinary line(s)");
  });

  it("offers checks against the person's own calendar, off until they choose it", async () => {
    mocks.call.mockResolvedValue({ status: "ok", kinds: [], timing: learned });
    render(LiveCompanionPanel);
    const box = screen.getByRole("checkbox", { name: /your own calendar, to-dos and reminders/ }) as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(box.closest("label")?.textContent).toContain("qwen3.5:4b in Ollama, on this computer");
    await fireEvent.click(box);
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { grounded_checks: true });
  });
});

describe("LiveCompanionPanel, apps Live cannot see into", () => {
  beforeEach(() => mocks.call.mockReset());

  it("lists the one sentence per app, and nothing when there is none", async () => {
    const sentence =
      "Live can't see what you type in Slack: start it with ACCESSIBILITY_ENABLED=1 set, then it can be read.";
    mocks.call.mockResolvedValue({ status: "ok", kinds: [], blind_spots: [{ app: "slack", sentence }] });
    render(LiveCompanionPanel);
    const list = await screen.findByTestId("live-blind-spots");
    expect(list.textContent).toContain(sentence);
  });

  it.each([
    ["no list", { status: "ok", kinds: [] }],
    ["an empty list", { status: "ok", kinds: [], blind_spots: [] }],
    ["not a list", { status: "ok", kinds: [], blind_spots: "slack" }],
  ])("shows nothing with %s", async (_label, answer) => {
    mocks.call.mockResolvedValue(answer);
    render(LiveCompanionPanel);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByTestId("live-blind-spots")).toBeNull();
  });

  it("counts what it raised lately and how each kind was answered, with no text", async () => {
    mocks.call.mockResolvedValue({
      status: "ok",
      kinds: [],
      answers_of_last: 20,
      answers: [
        {
          kind: "weekday_date",
          label: "A weekday that doesn't match its date",
          raised: 2,
          spoken: 1,
          thanks: 1,
          not_now: 1,
          muted_from_card: 0,
          not_now_days: 2,
          quiet: true,
          muted: false,
        },
        {
          kind: "arithmetic",
          label: "A sum that doesn't add up",
          raised: 1,
          spoken: 0,
          thanks: 0,
          not_now: 0,
          muted_from_card: 1,
          not_now_days: 0,
          quiet: false,
          muted: true,
        },
        {
          kind: "repeated_word",
          label: "Doubled words",
          raised: 0,
          spoken: 0,
          thanks: 0,
          not_now: 0,
          muted_from_card: 0,
          not_now_days: 0,
          quiet: false,
          muted: true,
        },
      ],
    });
    render(LiveCompanionPanel);
    const block = await screen.findByTestId("live-answers");
    expect(block.textContent).toContain("Of its last 20 cards, by kind.");
    expect(block.textContent).toContain(
      '2 raised (1 said aloud): 1 thanks, 1 not now. "Not now" on 2 days this week: shown, not spoken.',
    );
    expect(block.textContent).toContain("1 raised: 1 don't mention these. Muted.");
    expect(block.textContent).toContain("Doubled words");
  });

  it.each([
    ["a bare ok", { status: "ok" }],
    ["a refusal", { status: "error", message: "The live companion is not ready yet." }],
    ["an empty list", { status: "ok", kinds: [], answers: [] }],
    ["not a list", { status: "ok", kinds: [], answers: "weekday_date" }],
  ])("shows no answers block with %s", async (_label, answer) => {
    mocks.call.mockResolvedValue(answer);
    render(LiveCompanionPanel);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByTestId("live-answers")).toBeNull();
  });

  it("shows no answers block when the daemon does not answer", async () => {
    mocks.call.mockImplementation(async (method: string) => {
      if (method === "live_status") throw new Error("not connected");
      return { status: "ok" };
    });
    render(LiveCompanionPanel);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByTestId("live-answers")).toBeNull();
    expect(screen.getByTestId("live-panel")).toBeTruthy();
  });
});

describe("LiveCompanionPanel: where the text it reads goes", () => {
  const CARD = 'Pressing "Ask Heliox" on a card, or saying "fix it", sends that card\'s request to your model.';
  const STAYS = "The text it reads stays on this computer and in memory";
  const HERE =
    `${STAYS}. The end of the field you are typing in goes to your model, which runs on this computer, only with a ` +
    "question you ask.";
  const local = { provider: "ollama", cloud_provider: "" };
  const claude = { provider: "cloud", cloud_provider: "claude" };

  function said(model: object, sharing?: string, elsewhere = ""): string {
    mocks.call.mockReset();
    mocks.call.mockResolvedValue({ status: "ok", kinds: [] });
    mocks.update((value) => ({
      ...value,
      model,
      model_elsewhere: elsewhere,
      conversation: sharing === undefined ? undefined : { share_screen_text: sharing },
    }));
    const { unmount } = render(LiveCompanionPanel);
    const text = (screen.getByTestId("live-text-goes").textContent ?? "").trim();
    unmount();
    return text;
  }

  it.each(["auto", "on"])("with a model on this computer and %s: only there, with a question", (sharing) => {
    expect(said(local, sharing)).toBe(`${HERE} ${CARD}`);
  });

  it("names the cloud provider that answers when the model on this computer does not", () => {
    expect(said({ provider: "ollama", cloud_provider: "claude" }, "auto")).toBe(
      `${HERE} If that model does not answer, your request goes to Anthropic instead, with the last things you and ` +
        `Heliox said. ${CARD}`,
    );
  });

  it("says the text stays when no model gets it", () => {
    for (const [model, sharing, elsewhere] of [
      [local, "off", ""],
      [claude, "off", ""],
      [claude, "auto", ""],
      [{ provider: "subscription", subscription_provider: "claude" }, "auto", ""],
      [local, "auto", "192.168.1.20"],
    ] as const)
      expect(said(model, sharing, elsewhere)).toBe(`${STAYS}. ${CARD}`);
  });

  it.each([
    [claude, "", "Anthropic"],
    [{ provider: "subscription", subscription_provider: "codex" }, "", "OpenAI"],
    [{ provider: "cloud", cloud_provider: "" }, "", "the cloud model you chose"],
    [local, "192.168.1.20", "your model on another computer (192.168.1.20)"],
  ])("names another model that gets it once the person turned that on (%o %s)", (model, elsewhere, place) => {
    expect(said(model, "on", elsewhere)).toBe(
      `${STAYS}, except the end of the field you are typing in: it goes to ${place} with a question you ask, because ` +
        `share_screen_text is on in config.toml. ${CARD}`,
    );
  });

  it("names everything it keeps", () => {
    mocks.call.mockResolvedValue({ status: "ok", kinds: [] });
    render(LiveCompanionPanel);
    expect((screen.getByTestId("live-keeps").textContent ?? "").replace(/\s+/g, " ").trim()).toBe(
      "Besides the record of what you let it read, four things are kept: which kinds of correction you found useful, " +
        'which ones you said "not now" to, the names of apps it cannot see into, and how long your pauses last. None of ' +
        "them holds text you typed. Clear them in Your data.",
    );
  });

  it("says what holds for every setting until the settings are in", () => {
    expect(said(local)).toBe(
      `${STAYS}, except the end of the field you are typing in: it can go to your model with a question you ask, by ` +
        `default only to a model on this computer, and to another one only if you turned that on. ${CARD}`,
    );
  });
});
