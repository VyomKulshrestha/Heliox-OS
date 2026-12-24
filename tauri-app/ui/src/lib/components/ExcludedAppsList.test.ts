import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { writable } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";

const mocks = vi.hoisted(() => ({ call: vi.fn(), updateSectionDetailed: vi.fn(), store: null as unknown }));

vi.mock("../api/daemon", () => ({ call: mocks.call }));
vi.mock("../stores/settings", () => {
  const store = writable({ timeline: { enabled: false, retention_days: 7, excluded_apps: ["1password", "Slack"] } });
  mocks.store = store;
  return { settings: { subscribe: store.subscribe, updateSectionDetailed: mocks.updateSectionDetailed } };
});

import ExcludedAppsList, { addProblem, appKey } from "./ExcludedAppsList.svelte";

function setList(list: string[]) {
  (mocks.store as ReturnType<typeof writable>).set({
    timeline: { enabled: false, retention_days: 7, excluded_apps: list },
    live: { app_mode: "only", only_apps: ["Notepad", "Code"] },
  });
}

describe("appKey and addProblem match the daemon's rules", () => {
  it("treats case, spaces and a trailing .exe as the same name", () => {
    expect(appKey("  Slack.EXE ")).toBe("slack");
    expect(appKey("Keychain Access")).toBe("keychain access");
  });

  it("refuses empty, too long, duplicate and the 51st name", () => {
    expect(addProblem([], "   ")).toBe("Type an app's name first.");
    expect(addProblem([], ".exe")).toBe("Type an app's name first.");
    expect(addProblem([], "x".repeat(81))).toContain("at most 80 characters");
    expect(addProblem(["Slack"], "slack.exe")).toBe("Slack is already in the list.");
    const fifty = Array.from({ length: 50 }, (_, i) => `app${i}`);
    expect(addProblem(fifty, "Notes")).toContain("up to 50 apps");
    expect(addProblem(fifty.slice(1), "Notes")).toBe("");
  });
});

describe("ExcludedAppsList", () => {
  beforeEach(() => {
    mocks.call.mockReset();
    mocks.updateSectionDetailed.mockReset();
    mocks.updateSectionDetailed.mockResolvedValue({ ok: true, message: "" });
    setList(["1password", "Slack"]);
  });

  it("shows the list with what is always excluded, and never says opt-in", () => {
    render(ExcludedAppsList, { props: { place: "live" } });
    expect(screen.getByText("Apps Heliox never reads")).toBeTruthy();
    expect(screen.getByText("Slack")).toBeTruthy();
    expect(
      screen.getByText(
        "Password fields, password managers and Heliox's own window are never read, whatever the list holds.",
      ),
    ).toBeTruthy();
    expect(document.body.textContent?.toLowerCase()).not.toContain("opt-in");
  });

  it("adds a typed name to the one timeline setting", async () => {
    render(ExcludedAppsList, { props: { place: "live" } });
    await fireEvent.input(screen.getByLabelText("App name"), { target: { value: "  Notes  " } });
    await fireEvent.click(screen.getByRole("button", { name: "Add app" }));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("timeline", {
      excluded_apps: ["1password", "Slack", "Notes"],
    });
    expect((await screen.findByRole("status")).textContent).toContain("Added Notes.");
  });

  it("does not save a duplicate", async () => {
    render(ExcludedAppsList, { props: { place: "live" } });
    await fireEvent.input(screen.getByLabelText("App name"), { target: { value: "SLACK.exe" } });
    await fireEvent.click(screen.getByRole("button", { name: "Add app" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Slack is already in the list.");
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled();
  });

  it("removes one app", async () => {
    render(ExcludedAppsList, { props: { place: "timeline" } });
    await fireEvent.click(screen.getByRole("button", { name: "Remove Slack" }));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("timeline", { excluded_apps: ["1password"] });
  });

  it("adds the app that was in front before Heliox, from live_status", async () => {
    mocks.call.mockResolvedValue({ status: "ok", last_app: "WINWORD" });
    render(ExcludedAppsList, { props: { place: "live" } });
    await fireEvent.click(screen.getByRole("button", { name: "Add the app in front" }));
    expect(mocks.call).toHaveBeenCalledWith("live_status", { front: true });
    await waitFor(() =>
      expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("timeline", {
        excluded_apps: ["1password", "Slack", "WINWORD"],
      }),
    );
  });

  it("says so when no other app has been seen", async () => {
    mocks.call.mockResolvedValue({ status: "ok", last_app: "" });
    render(ExcludedAppsList, { props: { place: "live" } });
    await fireEvent.click(screen.getByRole("button", { name: "Add the app in front" }));
    expect((await screen.findByRole("alert")).textContent).toContain("has not seen another app in front yet");
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled();
  });

  it("the only-these list saves to its own setting and says what each change does", async () => {
    mocks.updateSectionDetailed.mockImplementation(async (_section: string, values: { only_apps: string[] }) => {
      (mocks.store as ReturnType<typeof writable>).set({
        timeline: { enabled: false, retention_days: 7, excluded_apps: ["Slack"] },
        live: { app_mode: "only", only_apps: values.only_apps },
      });
      return { ok: true, message: "" };
    });
    render(ExcludedAppsList, { props: { place: "live", kind: "only" } });
    expect(screen.getByRole("list", { name: "Apps Heliox may read" }).textContent).toContain("Notepad");
    expect(screen.queryByText("Slack")).toBeNull();

    const field = screen.getByLabelText("App name");
    await fireEvent.input(field, { target: { value: "Notes" } });
    await fireEvent.click(screen.getByRole("button", { name: "Add app" }));
    expect(mocks.updateSectionDetailed).toHaveBeenCalledWith("live", { only_apps: ["Notepad", "Code", "Notes"] });
    expect((await screen.findByRole("status")).textContent).toBe("Added Notes. Heliox may read it from its next look.");
    await waitFor(() => expect(document.activeElement).toBe(field));

    await fireEvent.click(screen.getByRole("button", { name: "Remove Notepad" }));
    await waitFor(() => expect(document.activeElement?.getAttribute("aria-label")).toBe("Remove Code"));
    await fireEvent.click(screen.getByRole("button", { name: "Remove Code" }));
    await waitFor(() => expect(document.activeElement?.getAttribute("aria-label")).toBe("Remove Notes"));
    await fireEvent.click(screen.getByRole("button", { name: "Remove Notes" }));
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(screen.getByText("Your list is empty, so Heliox reads nothing.")).toBeTruthy();
  });

  it("does not list the frame many Store apps share", async () => {
    mocks.call.mockResolvedValue({ status: "ok", last_app: "ApplicationFrameHost" });
    render(ExcludedAppsList, { props: { place: "live", kind: "only" } });
    await fireEvent.click(screen.getByRole("button", { name: "Add the app in front" }));
    expect((await screen.findByRole("alert")).textContent).toContain("under a name many apps share");
    expect(mocks.updateSectionDetailed).not.toHaveBeenCalled();
  });

  it("the timeline's copy says what exclusion means there and has no front-app button", () => {
    render(ExcludedAppsList, { props: { place: "timeline" } });
    expect(screen.getByText(/Windows of these apps are never recorded/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add the app in front" })).toBeNull();
  });

  it("puts nothing in place when the person does not approve", async () => {
    mocks.updateSectionDetailed.mockResolvedValue({ ok: false, cancelled: true, message: "Not changed." });
    render(ExcludedAppsList, { props: { place: "timeline" } });
    await fireEvent.click(screen.getByRole("button", { name: "Remove Slack" }));
    expect((await screen.findByRole("status")).textContent?.trim()).toBe("Not changed.");
    expect(screen.getByText("Slack")).toBeTruthy();
  });
});
