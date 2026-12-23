import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import "../../i18n";
import { capText, parseCap, planCostFrom, usdText, type PlanCost } from "../utils/costCap";
import ConfirmDialog from "./ConfirmDialog.svelte";
import CostLine from "./CostLine.svelte";

const priced: PlanCost = {
  task_id: "t1",
  line: "Spent so far: $0.035. Earlier tasks like this cost $0.024 to $0.056 to run.",
  details: [
    "No step of this plan calls a model, but Heliox's own checks may.",
    "The range rests on 5 earlier tasks on this computer.",
  ],
  can_cap: true,
  cap_usd: 0.5,
};

const step = {
  action_type: "file_delete",
  target: "C:\\w\\old.txt",
  requires_root: false,
  destructive: true,
  index: 0,
  parameters: {},
};

const limitBox = () => screen.getByLabelText("Stop and ask if this task passes, in dollars") as HTMLInputElement;

describe("the amount someone types", () => {
  it("reads dollars with a point or a comma, and empty or 0 as no limit", () => {
    expect(parseCap("0,50")).toEqual({ ok: true, usd: 0.5 });
    expect(parseCap("$1.25")).toEqual({ ok: true, usd: 1.25 });
    expect(parseCap(" ")).toEqual({ ok: true, usd: null });
    expect(parseCap("0")).toEqual({ ok: true, usd: null });
    for (const text of ["-1", "ten", "1e9", "1.2.3"]) expect(parseCap(text)).toEqual({ ok: false });
    expect([capText(0.5), capText(0.125), capText(null)]).toEqual(["0.50", "0.125", ""]);
  });

  it("writes an amount as the daemon does", () => {
    const amounts = [0, 0.00004, 0.0001, 0.0012, 0.005, 0.00999, 0.035, 0.0567, 0.105, 0.5, 1.25, 1000];
    expect(amounts.map(usdText)).toEqual([
      "$0.00",
      "less than $0.0001",
      "$0.0001",
      "$0.0012",
      "$0.005",
      "$0.01",
      "$0.035",
      "$0.057",
      "$0.105",
      "$0.50",
      "$1.25",
      "$1000.00",
    ]);
  });

  it("ignores a plan without cost fields, as an older daemon sends it", () => {
    expect(planCostFrom(undefined)).toBeUndefined();
    expect(planCostFrom({ spent_usd: 1 })).toBeUndefined();
  });
});

describe("CostLine", () => {
  it("shows the line, and what it rests on one click away", async () => {
    render(CostLine, { cost: priced });
    expect(screen.getByText(priced.line, { exact: false })).toBeTruthy();
    const basis = screen.getByRole("button", { name: "What this rests on" });
    expect(screen.getByText(priced.details[0]).closest("ul")!.hidden).toBe(true);
    await fireEvent.click(basis);
    expect(basis.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText(priced.details[0]).closest("ul")!.hidden).toBe(false);
  });

  it.each([
    "No model charge: the model runs on this computer.",
    "This counts against your subscription's own limits. Heliox has no price for it.",
  ])("offers no limit where there is no charge: %s", (line) => {
    render(CostLine, { cost: { ...priced, line, details: [], can_cap: false }, editable: true });
    expect(screen.getByText(line)).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("sets the limit from the keyboard and says what the daemon answered", async () => {
    const onsetcap = vi.fn().mockResolvedValueOnce("This task has already used $0.035.").mockResolvedValueOnce("");
    render(CostLine, { cost: priced, cap: "0.50", editable: true, onsetcap });
    await fireEvent.input(limitBox(), { target: { value: "0.01" } });
    await fireEvent.submit(limitBox().form!); // Enter in the field
    expect(onsetcap).toHaveBeenLastCalledWith(0.01);
    expect(await screen.findByText("This task has already used $0.035.")).toBeTruthy();
    await fireEvent.input(limitBox(), { target: { value: "2" } });
    await fireEvent.submit(limitBox().form!);
    expect(await screen.findByText("Heliox asks again at $2.00.")).toBeTruthy();
    await fireEvent.input(limitBox(), { target: { value: "lots" } });
    expect(limitBox().getAttribute("aria-invalid")).toBe("true");
    expect((screen.getByRole("button", { name: "Set limit" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("the approval card", () => {
  const approve = () => screen.getByRole("button", { name: /approve/i });

  it("sends the limit only when it was changed", async () => {
    const onconfirm = vi.fn();
    render(ConfirmDialog, { actions: [step], cost: priced, onconfirm, ondeny: vi.fn() });
    expect(limitBox().value).toBe("0.50");
    await fireEvent.click(approve());
    expect(onconfirm).toHaveBeenLastCalledWith([0]);
    await fireEvent.input(limitBox(), { target: { value: "" } });
    await fireEvent.click(approve());
    expect(onconfirm).toHaveBeenLastCalledWith([0], null);
    await fireEvent.input(limitBox(), { target: { value: "x" } });
    expect((approve() as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows no cost line without the field", () => {
    render(ConfirmDialog, { actions: [step], onconfirm: vi.fn(), ondeny: vi.fn() });
    expect(screen.queryByTestId("plan-cost")).toBeNull();
  });

  it("asks a task that reached its limit for a new one, or stops it", async () => {
    const onconfirm = vi.fn();
    const ondeny = vi.fn();
    const reason = "This task reached its limit of $0.07 for model calls. Set a new limit in the window, or stop.";
    render(ConfirmDialog, {
      actions: [{ ...step, action_type: "cost_limit", target: "Go on, with a new limit of $0.14" }],
      reason,
      costPause: { offeredUsd: 0.14 },
      onconfirm,
      ondeny,
    });
    expect(screen.getByText("This task reached its limit")).toBeTruthy();
    expect(screen.getByText(reason)).toBeTruthy();
    expect(limitBox().value).toBe("0.14");
    await fireEvent.click(screen.getByRole("button", { name: "Go on" }));
    expect(onconfirm).toHaveBeenLastCalledWith([0], 0.14);
    await fireEvent.click(screen.getByRole("button", { name: "Stop the task" }));
    expect(ondeny).toHaveBeenCalledOnce();
  });
});
