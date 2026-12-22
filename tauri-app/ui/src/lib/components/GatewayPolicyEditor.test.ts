import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GatewayPolicyEditor from "./GatewayPolicyEditor.svelte";
import daemonProfiles from "../../../tests/visual/fixtures/gateway-source-profiles.json";

const daemonMocks = vi.hoisted(() => ({ call: vi.fn(), onNotification: vi.fn(), offNotification: vi.fn() }));

vi.mock("../api/daemon", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/daemon")>();
  return { ...actual, ...daemonMocks };
});

afterEach(cleanup);

type Profile = {
  max_tier: Record<string, number>;
  deny_action_types: string[];
  allow_root: boolean;
  fixed_deny_action_types?: string[];
};

const autonomous: Profile = {
  max_tier: { shell: 1, browsing: 2, system_control: 1, other: 1 },
  deny_action_types: [],
  allow_root: false,
};

function serve(profiles: Record<string, Profile>, update: Record<string, unknown> = { status: "ok" }) {
  daemonMocks.call.mockImplementation((method: string) => {
    if (method === "gateway_policy_get") return Promise.resolve({ status: "ok", profiles });
    if (method === "gateway_policy_update") return Promise.resolve(update);
    return Promise.resolve({ status: "ok" });
  });
}

function select(label: string): HTMLSelectElement {
  return screen.getByLabelText(label) as HTMLSelectElement;
}

function announce(change: { method: string; section?: string }) {
  const handler = daemonMocks.onNotification.mock.calls[0][0] as (method: string, params: unknown) => void;
  handler("config_updated", { section: "", ...change });
}

function policyLoads(): number {
  return daemonMocks.call.mock.calls.filter(([method]) => method === "gateway_policy_get").length;
}

describe("gateway policy result handling", () => {
  beforeEach(() => {
    daemonMocks.call.mockReset();
    daemonMocks.onNotification.mockReset();
    daemonMocks.offNotification.mockReset();
  });

  it("does not claim a rejected security policy was saved", async () => {
    serve({ autonomous }, { status: "error", message: "Policy validation failed" });

    render(GatewayPolicyEditor);
    await fireEvent.change(await screen.findByLabelText("shell ceiling for autonomous"), { target: { value: "2" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect((await screen.findByRole("alert")).textContent).toContain("Policy validation failed");
    expect(daemonMocks.call.mock.calls).toEqual([
      ["gateway_policy_get"],
      ["gateway_policy_update", expect.any(Object)],
    ]);
    expect(screen.queryByText(/Saved/)).toBeNull();
  });
});

describe("gateway policy editing", () => {
  beforeEach(() => {
    daemonMocks.call.mockReset();
    daemonMocks.onNotification.mockReset();
    daemonMocks.offNotification.mockReset();
  });

  it("puts a wider ceiling back when the person does not approve it, with no error", async () => {
    serve(
      { autonomous },
      { status: "cancelled", message: "Nothing was changed.", settings: ["gateway.autonomous.shell"] },
    );

    render(GatewayPolicyEditor);
    await fireEvent.change(await screen.findByLabelText("shell ceiling for autonomous"), { target: { value: "3" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect((await screen.findByRole("status")).textContent).toBe("Not changed.");
    expect(select("shell ceiling for autonomous").value).toBe("1");
    expect(screen.queryByRole("alert")).toBeNull();
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("saves a lower ceiling directly", async () => {
    serve({ autonomous });

    render(GatewayPolicyEditor);
    await fireEvent.change(await screen.findByLabelText("shell ceiling for autonomous"), { target: { value: "0" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("button", { name: "✓ Saved" })).toBeTruthy();
    expect(screen.queryByText("Not changed.")).toBeNull();
  });

  it("shows READ_ONLY (tier 0) for a family the daemon policy leaves unset", async () => {
    serve({ autonomous: { ...autonomous, max_tier: { shell: 1 } } });
    render(GatewayPolicyEditor);
    await screen.findByLabelText("shell ceiling for autonomous");

    for (const family of ["browsing", "system_control", "other"]) {
      const box = select(`${family} ceiling for autonomous`);
      expect(box.value).toBe("0");
      expect(box.selectedOptions[0].textContent).toBe("READ_ONLY");
    }
    expect(select("shell ceiling for autonomous").value).toBe("1");
    // Showing the default is not an edit, so there is nothing to save yet.
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("sends tier 4 when chosen and leaves the unset families out of the save", async () => {
    serve({ autonomous: { ...autonomous, max_tier: { shell: 1 } } });
    render(GatewayPolicyEditor);

    await fireEvent.change(await screen.findByLabelText("shell ceiling for autonomous"), { target: { value: "4" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(daemonMocks.call).toHaveBeenCalledWith("gateway_policy_update", {
        profile: "autonomous",
        max_tier: { shell: 4 },
      }),
    );
  });

  it("sends only the fields the person changed", async () => {
    serve({ autonomous });
    render(GatewayPolicyEditor);

    await fireEvent.change(await screen.findByLabelText("browsing ceiling for autonomous"), { target: { value: "0" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(daemonMocks.call).toHaveBeenCalledWith("gateway_policy_update", {
        profile: "autonomous",
        max_tier: { browsing: 0 },
      }),
    );

    // After a save the profile is clean again, so the next save carries only the new change.
    await fireEvent.click(screen.getByLabelText("Toggle root access for autonomous"));
    const save = screen.getByRole("button", { name: /Save/ }) as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    await fireEvent.click(save);
    await waitFor(() =>
      expect(daemonMocks.call).toHaveBeenLastCalledWith("gateway_policy_update", {
        profile: "autonomous",
        allow_root: true,
      }),
    );
  });

  it("reloads when the policy changes elsewhere and there are no unsaved edits", async () => {
    serve({ autonomous });
    render(GatewayPolicyEditor);
    await screen.findByLabelText("shell ceiling for autonomous");

    serve({ autonomous: { ...autonomous, max_tier: { ...autonomous.max_tier, shell: 3 } } });
    announce({ method: "gateway_policy_update" });

    await waitFor(() => expect(select("shell ceiling for autonomous").value).toBe("3"));
    expect(policyLoads()).toBe(2);
  });

  it("keeps unsaved edits when the policy changes elsewhere", async () => {
    serve({ autonomous });
    render(GatewayPolicyEditor);
    await fireEvent.change(await screen.findByLabelText("shell ceiling for autonomous"), { target: { value: "2" } });

    serve({ autonomous: { ...autonomous, max_tier: { ...autonomous.max_tier, shell: 3 } } });
    announce({ method: "gateway_policy_update" });
    await Promise.resolve();

    expect(policyLoads()).toBe(1);
    expect(select("shell ceiling for autonomous").value).toBe("2");
  });

  it("ignores changes to unrelated settings and stops listening when closed", async () => {
    serve({ autonomous });
    const { unmount } = render(GatewayPolicyEditor);
    await screen.findByLabelText("shell ceiling for autonomous");

    announce({ method: "update_config", section: "voice" });
    expect(policyLoads()).toBe(1);

    const handler = daemonMocks.onNotification.mock.calls[0][0];
    unmount();
    expect(daemonMocks.offNotification).toHaveBeenCalledWith(handler);
  });

  it("shows the denials Heliox fixes as fixed, apart from the saved ones, and never sends them", async () => {
    serve({
      autonomous: { ...autonomous, deny_action_types: ["power_shutdown"], fixed_deny_action_types: ["screen_ocr"] },
    });

    render(GatewayPolicyEditor);
    const fixed = await screen.findByLabelText("Fixed denials for autonomous");
    expect(fixed.textContent).toContain("screen_ocr");
    expect(fixed.textContent).not.toContain("power_shutdown");
    expect(screen.getByText(/No setting here lifts them/)).toBeTruthy();

    await fireEvent.change(select("shell ceiling for autonomous"), { target: { value: "0" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(daemonMocks.call.mock.calls).toContainEqual([
        "gateway_policy_update",
        { profile: "autonomous", max_tier: { shell: 0 } },
      ]),
    );
  });

  it("shows the phone profile, with the reads only someone at the computer may do as fixed", async () => {
    serve(daemonProfiles as unknown as Record<string, Profile>);

    render(GatewayPolicyEditor);
    const fixed = await screen.findByLabelText("Fixed denials for phone");
    for (const actionType of ["screenshot", "clipboard_read", "env_get", "process_info", "schedule_create"]) {
      expect(fixed.textContent).toContain(actionType);
    }
    expect(screen.getByText(/A request from a paired phone never runs these/)).toBeTruthy();
    expect(screen.getByLabelText("shell ceiling for phone")).toBeTruthy();
  });
});
