import { render } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import PresenceLine from "./PresenceLine.svelte";
import { voicePresence } from "../stores/presence";

function line(container: HTMLElement): HTMLElement {
  return container.querySelector('[data-testid="presence-line"]') as HTMLElement;
}

describe("PresenceLine", () => {
  afterEach(() => {
    voicePresence.reset();
    vi.useRealTimers();
  });

  it("is hidden at rest so the row's own border shows", () => {
    const { container } = render(PresenceLine, { mode: "idle" });
    expect(line(container).dataset.state).toBe("idle");
    expect(line(container).classList.contains("idle")).toBe(true);
  });

  it("follows the microphone level while listening", async () => {
    voicePresence.setListening(true);
    voicePresence.setLevel(0.5);
    const { container } = render(PresenceLine, { mode: "listening" });
    const bar = line(container).querySelector(".bar") as HTMLElement;
    const scale = Number(/scaleX\(([\d.]+)\)/.exec(bar.style.transform)?.[1]);
    expect(scale).toBeCloseTo(0.54, 5);
  });

  it("sweeps a segment while working and rests it in the centre after 12 seconds", async () => {
    vi.useFakeTimers();
    const { container } = render(PresenceLine, { mode: "working" });
    expect(line(container).querySelector(".segment")).not.toBeNull();
    expect(line(container).classList.contains("settled")).toBe(false);
    await vi.advanceTimersByTimeAsync(12_000);
    expect(line(container).classList.contains("settled")).toBe(true);
  });

  it("is full width and still while waiting on you", () => {
    const { container } = render(PresenceLine, { mode: "waiting" });
    const bar = line(container).querySelector(".bar") as HTMLElement;
    expect(line(container).dataset.state).toBe("waiting");
    expect(bar.style.transform).toBe("scaleX(1)");
  });
});
