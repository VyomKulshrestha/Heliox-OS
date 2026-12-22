import { afterEach, describe, expect, it, vi } from "vitest";
import { FrameLoop, tokenRgb } from "./motion";

describe("FrameLoop", () => {
  afterEach(() => vi.unstubAllGlobals());

  function fakeFrames() {
    const queue = new Map<number, FrameRequestCallback>();
    let next = 1;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      queue.set(next, cb);
      return next++;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => queue.delete(id));
    let now = 0;
    return {
      pending: () => queue.size,
      frame() {
        now += 16;
        const callbacks = [...queue.values()];
        queue.clear();
        for (const cb of callbacks) cb(now);
      },
    };
  }

  it("requests no frame until started, and none after its step says it is done", () => {
    const frames = fakeFrames();
    let left = 2;
    const loop = new FrameLoop(() => --left > 0);
    expect(frames.pending()).toBe(0);
    loop.start();
    expect(loop.running).toBe(true);
    frames.frame();
    expect(frames.pending()).toBe(1);
    frames.frame();
    expect(frames.pending()).toBe(0);
    expect(loop.running).toBe(false);
  });

  it("stops at once when stop() is called, also from inside its step", () => {
    const frames = fakeFrames();
    const outside = new FrameLoop(() => true);
    outside.start();
    outside.stop();
    expect(frames.pending()).toBe(0);

    const inside: FrameLoop = new FrameLoop(() => {
      inside.stop();
      return true;
    });
    inside.start();
    frames.frame();
    expect(frames.pending()).toBe(0);
    expect(inside.running).toBe(false);
  });
});

describe("tokenRgb", () => {
  it("reads a hex token of the theme and falls back when it is missing", () => {
    const tokens: Record<string, string> = { "--test-colour": " #5fd6ea", "--short": "#fff" };
    const spy = vi.spyOn(window, "getComputedStyle").mockReturnValue({
      getPropertyValue: (name: string) => tokens[name] ?? "",
    } as unknown as CSSStyleDeclaration);
    expect(tokenRgb("--test-colour")).toBe("95, 214, 234");
    expect(tokenRgb("--short")).toBe("255, 255, 255");
    expect(tokenRgb("--not-a-token", "1, 2, 3")).toBe("1, 2, 3");
    spy.mockRestore();
  });
});
