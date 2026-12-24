import { cleanup, fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";
import NarrationPanel from "./NarrationPanel.svelte";
import SupervisionPanel from "./SupervisionPanel.svelte";

const daemonMocks = vi.hoisted(() => ({ call: vi.fn(), onNotification: vi.fn(), offNotification: vi.fn() }));

vi.mock("../api/daemon", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/daemon")>();
  return {
    ...actual,
    call: daemonMocks.call,
    onNotification: daemonMocks.onNotification,
    offNotification: daemonMocks.offNotification,
  };
});

const narrationStatus = {
  status: "ok",
  enabled: false,
  narrate_steps: true,
  interrupt_on_risk: true,
  proactive_review_enabled: true,
  live_corrections_enabled: true,
  follow_up_enabled: true,
  confirm_timeout_seconds: 120,
  advisory_timeout_seconds: 5,
};

afterEach(cleanup);

describe("companion settings result handling", () => {
  beforeEach(() => {
    daemonMocks.call.mockReset();
    daemonMocks.onNotification.mockReset();
    daemonMocks.offNotification.mockReset();
  });

  it("saves only the narration fields changed here and follows outside changes while clean", async () => {
    let daemonState = { ...narrationStatus };
    daemonMocks.call.mockImplementation((method: string, params?: Record<string, unknown>) => {
      if (method === "narration_status") return Promise.resolve(daemonState);
      if (method === "proactive_learning_status") return Promise.resolve({ status: "ok", patterns: {} });
      if (method === "narration_config_update") {
        daemonState = { ...daemonState, ...(params as object) };
        return Promise.resolve({ status: "ok" });
      }
      throw new Error(`unexpected method: ${method}`);
    });
    render(NarrationPanel);
    const toggle = await screen.findByRole("button", { name: "Toggle Live Execution Narrator" });
    await vi.waitFor(() => expect(daemonMocks.onNotification).toHaveBeenCalled());
    const announce = (method: string) => {
      for (const [handler] of daemonMocks.onNotification.mock.calls) handler("config_updated", { method, section: "" });
    };

    daemonState = { ...daemonState, enabled: true }; // a voice command turned narration on
    announce("narration_config_update");
    await vi.waitFor(() => expect(toggle.classList.contains("active")).toBe(true));

    daemonState = { ...daemonState, narrate_steps: false }; // another window
    await fireEvent.click(toggle); // switched off here, not saved yet
    announce("narration_config_update");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(toggle.classList.contains("active")).toBe(false); // the unsaved edit survives

    await fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await vi.waitFor(() =>
      expect(daemonMocks.call).toHaveBeenCalledWith("narration_config_update", { enabled: false }),
    );
    expect(daemonState.narrate_steps).toBe(false);
  });

  it("puts risk interrupts back on when turning them off is not approved, with no error", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "narration_status") return Promise.resolve(narrationStatus);
      if (method === "proactive_learning_status") return Promise.resolve({ status: "ok", patterns: {} });
      if (method === "narration_config_update") {
        return Promise.resolve({ status: "cancelled", message: "Nothing was changed.", settings: [] });
      }
      throw new Error(`unexpected method: ${method}`);
    });
    render(NarrationPanel);
    const toggle = await screen.findByRole("button", { name: "Toggle risk interrupts" });
    await vi.waitFor(() => expect(toggle.hasAttribute("disabled")).toBe(false));
    await fireEvent.click(toggle);
    expect(toggle.classList.contains("active")).toBe(false);

    await fireEvent.click(screen.getByRole("button", { name: /save/i }));

    expect((await screen.findByRole("status")).textContent).toBe("Not changed.");
    expect(daemonMocks.call).toHaveBeenCalledWith("narration_config_update", { interrupt_on_risk: false });
    expect(toggle.classList.contains("active")).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not claim narration settings were saved after daemon rejection", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "narration_status") {
        return Promise.resolve({
          status: "ok",
          enabled: false,
          narrate_steps: true,
          interrupt_on_risk: true,
          proactive_review_enabled: true,
          live_corrections_enabled: true,
          follow_up_enabled: true,
          confirm_timeout_seconds: 120,
          advisory_timeout_seconds: 5,
        });
      }
      if (method === "proactive_learning_status") return Promise.resolve({ status: "ok", patterns: {} });
      if (method === "narration_config_update") {
        return Promise.resolve({ status: "error", message: "Narration runtime rejected the setting" });
      }
      throw new Error(`unexpected method: ${method}`);
    });

    render(NarrationPanel);
    await fireEvent.click(await screen.findByRole("button", { name: /save/i }));

    expect((await screen.findByRole("alert")).textContent).toContain("Narration runtime rejected the setting");
    expect(screen.queryByText("✓ Saved")).toBeNull();
  });

  it("confirms and validates narration learning resets", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "narration_status") {
        return Promise.resolve({
          status: "ok",
          enabled: false,
          narrate_steps: true,
          interrupt_on_risk: true,
          proactive_review_enabled: true,
          live_corrections_enabled: true,
          follow_up_enabled: true,
          confirm_timeout_seconds: 120,
          advisory_timeout_seconds: 5,
        });
      }
      if (method === "proactive_learning_status") {
        return Promise.resolve({ status: "ok", patterns: { terminal_error: { shown: 2, accepted: 1, dismissed: 1 } } });
      }
      if (method === "proactive_learning_reset") {
        return Promise.resolve({ status: "error", message: "Learning reset was rejected" });
      }
      throw new Error(`unexpected method: ${method}`);
    });

    render(NarrationPanel);
    await fireEvent.click(await screen.findByRole("button", { name: /reset learning/i }));
    expect(screen.getByRole("button", { name: "Confirm reset learning" })).toBeTruthy();
    expect(daemonMocks.call).toHaveBeenCalledTimes(2);

    await fireEvent.click(screen.getByRole("button", { name: "Confirm reset learning" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Learning reset was rejected");
    expect(daemonMocks.call).toHaveBeenCalledTimes(3);
  });

  it("does not claim supervision settings were saved after daemon rejection", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "supervision_status") {
        return Promise.resolve({
          status: "ok",
          enabled: false,
          keyboard_mouse_hook_enabled: false,
          cognitive_coaching_enabled: true,
          risk_pattern_detection_enabled: true,
          hook_healthy: false,
        });
      }
      if (method === "supervision_config_update") {
        return Promise.resolve({ status: "error", message: "Input hook could not start" });
      }
      throw new Error(`unexpected method: ${method}`);
    });

    render(SupervisionPanel);
    await fireEvent.click(await screen.findByRole("button", { name: /save/i }));

    expect((await screen.findByRole("alert")).textContent).toContain("Input hook could not start");
    expect(screen.queryByText("✓ Saved")).toBeNull();
  });

  it("says why the hook is not installed before a choice of apps, and not that it stopped", async () => {
    daemonMocks.call.mockResolvedValue({
      status: "ok",
      enabled: true,
      keyboard_mouse_hook_enabled: true,
      cognitive_coaching_enabled: true,
      risk_pattern_detection_enabled: true,
      hook_healthy: false,
      hook_waits_for_choice: true,
    });
    render(SupervisionPanel);
    const line = await screen.findByText(/The hook is not installed, because you have not let Heliox read any app/);
    expect(line.classList.contains("hook-status-bad")).toBe(false);
  });

  it("puts supervision back off with no error when the person says no in Heliox's dialog", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "supervision_status") {
        return Promise.resolve({
          status: "ok",
          enabled: false,
          keyboard_mouse_hook_enabled: false,
          cognitive_coaching_enabled: true,
          risk_pattern_detection_enabled: true,
          hook_healthy: false,
        });
      }
      if (method === "supervision_config_update") {
        return Promise.resolve({ status: "cancelled", message: "Nothing was changed." });
      }
      throw new Error(`unexpected method: ${method}`);
    });

    render(SupervisionPanel);
    const toggle = await screen.findByLabelText("Toggle User Manual Supervision");
    await fireEvent.click(toggle);
    await fireEvent.click(screen.getByRole("button", { name: /save/i }));

    expect((await screen.findByText("Not changed.")).getAttribute("role")).toBe("status");
    expect(daemonMocks.call).toHaveBeenCalledWith("supervision_config_update", { enabled: true });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByLabelText("Toggle User Manual Supervision").classList.contains("active")).toBe(false);
  });

  it("shows a paused line when supervision cannot read the screen, and nothing otherwise", async () => {
    const status = (screen_reading: unknown) => ({
      status: "ok",
      enabled: true,
      keyboard_mouse_hook_enabled: false,
      cognitive_coaching_enabled: true,
      risk_pattern_detection_enabled: true,
      hook_healthy: false,
      screen_reading,
    });
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "supervision_status") {
        return Promise.resolve(status({ available: false, reason: "tesseract not found", retry_in_seconds: 240 }));
      }
      throw new Error(`unexpected method: ${method}`);
    });
    const first = render(SupervisionPanel);
    const line = await screen.findByText(/Screen checks are paused/);
    expect(line.textContent).toContain("tesseract not found");
    expect(line.textContent).toContain("about 4 minutes");
    first.unmount();

    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "supervision_status") {
        return Promise.resolve(status({ available: true, reason: "", retry_in_seconds: null }));
      }
      throw new Error(`unexpected method: ${method}`);
    });
    render(SupervisionPanel);
    await screen.findByRole("button", { name: "Toggle cognitive coaching" });
    expect(screen.queryByText(/Screen checks are paused/)).toBeNull();
  });

  it("disables narration controls when status was not acknowledged", async () => {
    daemonMocks.call.mockImplementation((method: string) => {
      if (method === "narration_status") return Promise.resolve({ enabled: true });
      if (method === "proactive_learning_status") return Promise.resolve({ status: "ok", patterns: {} });
      throw new Error(`unexpected method: ${method}`);
    });

    render(NarrationPanel);

    expect((await screen.findByRole("alert")).textContent).toContain("Narration status is unavailable");
    expect((screen.getByRole("button", { name: /save/i }) as HTMLButtonElement).disabled).toBe(true);
  });
});
