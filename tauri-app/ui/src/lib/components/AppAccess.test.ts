import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { get, writable, type Writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";

const mocks = vi.hoisted(() => ({ call: vi.fn(), updateSectionDetailed: vi.fn(), store: null as unknown }));

vi.mock("../api/daemon", () => ({ call: mocks.call }));
vi.mock("../stores/settings", () => {
  const store = writable({});
  mocks.store = store;
  return { settings: { subscribe: store.subscribe, updateSectionDetailed: mocks.updateSectionDetailed } };
});

import AppAccess from "./AppAccess.svelte";
import LiveCompanionPanel from "./LiveCompanionPanel.svelte";
import TimelinePanel from "./TimelinePanel.svelte";

type Shape = { timeline: Record<string, unknown>; live: Record<string, unknown> };
const store = () => mocks.store as Writable<Shape>;
const EVERY = /^Every app except these/;
const ONLY = /^Only these apps/;
const NONE = /^None for now/;
const radio = (name: RegExp) => screen.getByRole("radio", { name }) as HTMLInputElement;

function setUp(live: Record<string, unknown>, access: Record<string, unknown> = {}) {
  store().set({
    timeline: { enabled: false, retention_days: 7, excluded_apps: ["Slack"] },
    live: { enabled: false, level: "balanced", read_focused_text: true, only_apps: [], ...live },
  });
  mocks.call.mockImplementation(async (method: string) =>
    method === "live_status" ? { status: "ok", kinds: [], app_access: access } : { status: "ok" },
  );
  mocks.updateSectionDetailed.mockImplementation(async (section: keyof Shape, values: Record<string, unknown>) => {
    store().update((now) => ({ ...now, [section]: { ...now[section], ...values } }));
    return { ok: true, message: "" };
  });
}

beforeEach(() => {
  mocks.call.mockReset();
  mocks.updateSectionDetailed.mockReset();
});

describe("AppAccess", () => {
  it("is one labelled radio group with the list of the mode in force", async () => {
    setUp({ app_mode: "except", only_apps: ["Notepad"] });
    render(AppAccess, { props: { place: "live" } });
    expect(screen.getByRole("radiogroup", { name: "Which apps Heliox may read" })).toBeTruthy();
    expect(radio(EVERY).checked).toBe(true);
    expect(screen.getByRole("list", { name: "Apps Heliox never reads" }).textContent).toContain("Slack");

    await fireEvent.click(radio(ONLY));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { app_mode: "only" });
    expect((await screen.findByRole("list", { name: "Apps Heliox may read" })).textContent).toContain("Notepad");
    expect(
      screen.getByText(/A step you ask Heliox to carry out in an app is not governed by this list\./),
    ).toBeTruthy();

    await fireEvent.click(radio(EVERY)); // each mode kept its own list
    expect((await screen.findByRole("list", { name: "Apps Heliox never reads" })).textContent).toContain("Slack");
  });

  it("goes back when the person does not approve the change", async () => {
    setUp({ app_mode: "only", only_apps: ["Notepad"] });
    mocks.updateSectionDetailed.mockResolvedValue({ ok: false, cancelled: true, message: "" });
    render(AppAccess, { props: { place: "live" } });
    await fireEvent.click(radio(EVERY));
    expect((await screen.findByRole("status")).textContent).toBe("Not changed.");
    expect(radio(ONLY).checked).toBe(true);
    expect(screen.getByText("Notepad")).toBeTruthy();
  });

  it("says before the choice when this system cannot name the app in front", async () => {
    setUp({ app_mode: "except" }, { names_front_app: false });
    render(AppAccess, { props: { place: "live" } });
    const warning = await screen.findByText(/cannot tell which app is in front/);
    for (const name of [ONLY, EVERY]) expect(radio(name).getAttribute("aria-describedby")).toContain(warning.id);
  });

  it.each(["settings_unreadable", "unknown_mode", "list_too_long", "list_unreadable"])(
    "says why nothing is read: %s",
    async (problem) => {
      setUp({ app_mode: problem === "unknown_mode" ? "sometimes" : "except" }, { problem });
      render(AppAccess, { props: { place: "live" } });
      expect((await screen.findByRole("alert")).textContent).toMatch(/reads nothing/);
    },
  );

  it.each([
    ["except", { reads_front_window_picture: true }, /covers only the window in front, never the windows beside it/],
    ["only", { reads_front_window_picture: true }, /covers only the window in front, never the windows beside it/],
    ["only", { reads_front_window_picture: false, knows_windows: true }, /the screen is not read on this system/],
    ["except", { reads_front_window_picture: false, knows_windows: true }, /only while every window on it is one/],
    ["except", { reads_front_window_picture: false, knows_windows: false }, /cannot tell which windows are on it/],
  ])("says what reading the screen covers before it is turned on: %s %o", async (mode, access, sentence) => {
    setUp({ app_mode: mode, ocr_fallback: false }, access);
    render(AppAccess, { props: { place: "live" } });
    expect(await screen.findByText(sentence)).toBeTruthy();
  });

  it("shows the same choice in the timeline, which records nothing before a choice", () => {
    setUp({ app_mode: "only", only_apps: ["Notepad"] });
    const { unmount } = render(TimelinePanel);
    expect(radio(ONLY).checked).toBe(true);
    expect(screen.getByText(/Only the apps listed below are recorded/)).toBeTruthy();
    unmount();
    setUp({ app_mode: "" });
    render(TimelinePanel);
    expect(radio(EVERY).checked || radio(ONLY).checked || radio(NONE).checked).toBe(false);
    expect(screen.getByText(/Nothing is recorded now, because you have not let Heliox read any app/)).toBeTruthy();
  });

  it("takes none for now as a choice, and says what Heliox can still do and what is kept", async () => {
    setUp({ app_mode: "except" });
    render(AppAccess, { props: { place: "live" } });
    await fireEvent.click(radio(NONE));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { app_mode: "none" });
    expect(await screen.findByText("You chose none for now, so Heliox reads no app by itself.")).toBeTruthy();
    expect(screen.getByText(/Heliox still does what you ask\. It does not know which app is in front/)).toBeTruthy();
    expect(screen.getByText(/Window names recorded earlier are kept until you clear them/)).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("says before a choice that no reader reads", () => {
    setUp({ app_mode: "" });
    render(AppAccess, { props: { place: "live" } });
    expect(screen.getByText(/not for Live, screen awareness, the timeline, clipboard history/)).toBeTruthy();
    expect(screen.getByText(/"what is this page" still work, because Heliox looks when you ask/i)).toBeTruthy();
  });
});

describe("turning Live on for the first time", () => {
  const toggle = () => screen.getByRole("button", { name: "Live companion" });

  it("asks which apps first, and turns on only with an answer", async () => {
    setUp({ app_mode: "" });
    render(LiveCompanionPanel);
    await fireEvent.click(toggle());
    const question = await screen.findByRole("heading", { name: "Which apps may Heliox read?" });
    await waitFor(() => expect(document.activeElement).toBe(question));
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled(); // nothing is on, nothing is chosen
    expect(radio(EVERY).checked || radio(ONLY).checked || radio(NONE).checked).toBe(false);
    expect(screen.getByText("Live is still off. Until you choose, Heliox reads no app by itself.")).toBeTruthy();
    const go = screen.getByRole("button", { name: "Turn Live on" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);

    await fireEvent.click(radio(ONLY));
    expect(screen.getByText("Your list is empty, so Heliox reads nothing.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Add the app in front" })).toBeTruthy();
    await waitFor(() => expect(go.disabled).toBe(false));
    await fireEvent.click(go);
    expect(mocks.updateSectionDetailed).toHaveBeenLastCalledWith("live", { enabled: true });
    await waitFor(() => expect(screen.queryByTestId("live-ask")).toBeNull());
    expect(document.activeElement).toBe(toggle());
  });

  it("asks again after none for now, and does not turn Live on with it", async () => {
    setUp({ app_mode: "none" });
    render(LiveCompanionPanel);
    await fireEvent.click(toggle());
    const go = (await screen.findByRole("button", { name: "Turn Live on" })) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled();
  });

  it("can be put off, and leaves Live off", async () => {
    setUp({ app_mode: "" });
    render(LiveCompanionPanel);
    await fireEvent.click(toggle());
    await fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    await waitFor(() => expect(screen.queryByTestId("live-ask")).toBeNull());
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled();
    expect(get(store()).live.enabled).toBe(false);
  });

  it("asks when Live was turned on by voice, and does not ask again once chosen", async () => {
    setUp({ app_mode: "", enabled: true });
    const { unmount } = render(LiveCompanionPanel);
    expect(await screen.findByText("Live is on, but it reads nothing until you choose.")).toBeTruthy();
    unmount();
    setUp({ app_mode: "only", only_apps: ["Notepad"] });
    render(LiveCompanionPanel);
    await fireEvent.click(toggle());
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { enabled: true });
    expect(screen.queryByTestId("live-ask")).toBeNull();
  });
});
