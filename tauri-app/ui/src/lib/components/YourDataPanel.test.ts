import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";

const daemonMocks = vi.hoisted(() => ({ call: vi.fn() }));

vi.mock("../api/daemon", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/daemon")>();
  return { ...actual, call: daemonMocks.call };
});

const settingsMocks = vi.hoisted(() => ({ updateSectionDetailed: vi.fn() }));
vi.mock("../stores/settings", async () => {
  const { writable } = await import("svelte/store");
  const store = writable({ clipboard: { history: false } });
  return { settings: { subscribe: store.subscribe, updateSectionDetailed: settingsMocks.updateSectionDetailed } };
});

import YourDataPanel from "./YourDataPanel.svelte";

const stores = [
  { key: "timeline", label: "Activity timeline", about: "Apps and titles.", size: "40.0 KB", items: 12 },
  { key: "notes", label: "Notes", about: "Your quick notes.", size: "120 bytes", items: 2 },
  {
    key: "clipboard",
    label: "Clipboard history",
    about: "Text you copied recently, in memory only.",
    size: "0 bytes",
    items: 0,
    memory_only: true,
  },
];

describe("YourDataPanel", () => {
  beforeEach(() => {
    daemonMocks.call.mockReset();
    daemonMocks.call.mockImplementation(async (method: string) => {
      if (method === "privacy_inventory" || method === "privacy_clear") return { status: "ok", stores };
      if (method === "backup_list")
        return { status: "ok", backups: [{ name: "heliox-backup-20261024-120000.zip", size: "2.0 KB", at: 1 }] };
      if (method === "backup_create") return { status: "ok", path: "C:/Users/me/Downloads/heliox-backup.zip" };
      if (method === "backup_restore") return { status: "ok", restored: ["notes.json"] };
      if (method === "timeline_forget") return { status: "ok", removed: 3 };
      return { status: "ok" };
    });
  });

  it("asks Heliox to clear a store with one click and sends no approval of its own", async () => {
    render(YourDataPanel);
    await waitFor(() => expect(screen.getByText("Notes")).toBeTruthy());

    await fireEvent.click(screen.getByRole("button", { name: "Clear Notes" }));

    await waitFor(() => expect(daemonMocks.call).toHaveBeenCalledWith("privacy_clear", { key: "notes" }));
  });

  it("says nothing was deleted, not an error, when the person says no in Heliox's dialog", async () => {
    daemonMocks.call.mockImplementation(async (method: string) => {
      if (method === "privacy_clear") return { status: "cancelled", message: "Nothing was deleted." };
      if (method === "privacy_inventory") return { status: "ok", stores };
      return { status: "ok", backups: [] };
    });
    render(YourDataPanel);
    await waitFor(() => expect(screen.getByText("Notes")).toBeTruthy());

    await fireEvent.click(screen.getByRole("button", { name: "Clear Notes" }));

    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Nothing was deleted."));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("forgets the last hour, backs up and restores", async () => {
    render(YourDataPanel);
    await waitFor(() => expect(screen.getByText("Activity timeline")).toBeTruthy());

    await fireEvent.click(screen.getByRole("button", { name: "Forget last hour" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Removed 3 timeline entries"));

    await fireEvent.click(screen.getByRole("button", { name: "Back up to Downloads" }));
    expect(daemonMocks.call).toHaveBeenCalledWith("backup_create", { include_timeline: false });

    const restore = screen.getByRole("button", { name: "Restore heliox-backup-20261024-120000.zip" });
    await fireEvent.click(restore);
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Restored: notes.json."));
    expect(daemonMocks.call).toHaveBeenCalledWith("backup_restore", { name: "heliox-backup-20261024-120000.zip" });
  });

  it("shows the record of what Live may read, newest first, a few lines until asked for all", async () => {
    const entry = (app: string) => ({
      at: "2026-12-24T14:02:11+00:00",
      changed: [{ what: "app added", list: "only these apps", app }],
      live: "on",
      "may read": "only these apps",
      "only these apps": [app],
      how: "a click in the window",
    });
    const row = { key: "live_consent", label: "What Live may read", about: "", size: "1.0 KB", items: 7 };
    daemonMocks.call.mockImplementation(async (method: string) => {
      if (method === "privacy_inventory") return { status: "ok", stores: [...stores, row] };
      if (method === "live_consent_record")
        return { status: "ok", entries: ["G", "F", "E", "D", "C", "B", "A"].map(entry), total: 7 };
      return { status: "ok", backups: [] };
    });
    render(YourDataPanel);
    const list = await screen.findByRole("list", { name: "What Heliox may read, newest first" });
    expect(list.children).toHaveLength(5);
    expect(list.children[0].textContent).toContain('Added G to "Only these apps". May read: only G.');
    await fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
    expect(list.children).toHaveLength(7);
    expect(screen.getByRole("button", { name: "Clear What Live may read" })).toBeTruthy();
  });

  it("turns clipboard history on from its row and shows it is memory only", async () => {
    settingsMocks.updateSectionDetailed.mockResolvedValue({ ok: true });
    render(YourDataPanel);
    await waitFor(() => expect(screen.getByText("Clipboard history")).toBeTruthy());
    expect(screen.getByText(/in memory only$/)).toBeTruthy();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Keep" }));
    await waitFor(() =>
      expect(settingsMocks.updateSectionDetailed).toHaveBeenCalledWith("clipboard", { history: true }),
    );
    await waitFor(() => expect(screen.getByText("Clipboard history is on.")).toBeTruthy());
  });

  it("says not changed, not an error, when the person keeps clipboard history off in Heliox's dialog", async () => {
    settingsMocks.updateSectionDetailed.mockResolvedValue({ ok: false, cancelled: true, message: "Not changed." });
    render(YourDataPanel);
    await waitFor(() => expect(screen.getByText("Clipboard history")).toBeTruthy());

    await fireEvent.click(screen.getByRole("checkbox", { name: "Keep" }));

    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Not changed."));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
