import { afterEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";
import { HEARD_MS, isActive, presenceState, voicePresence } from "./presence";

const none = { listening: false, heard: false, speaking: false, working: false, waitingOnYou: false };

describe("presenceState", () => {
  it("is idle when nothing is happening", () => {
    expect(presenceState(none)).toBe("idle");
    expect(isActive("idle")).toBe(false);
  });

  it("puts waiting on you first, then speaking, heard, working and listening", () => {
    const all = { listening: true, heard: true, speaking: true, working: true, waitingOnYou: true };
    expect(presenceState(all)).toBe("waiting");
    expect(presenceState({ ...all, waitingOnYou: false })).toBe("speaking");
    expect(presenceState({ ...all, waitingOnYou: false, speaking: false })).toBe("heard");
    expect(presenceState({ ...none, working: true, listening: true })).toBe("working");
    expect(presenceState({ ...none, listening: true })).toBe("listening");
  });

  it("counts listening, heard, working and speaking as active, never waiting or idle", () => {
    expect(["listening", "heard", "working", "speaking"].every((s) => isActive(s as never))).toBe(true);
    expect(isActive("waiting")).toBe(false);
  });
});

describe("voicePresence", () => {
  afterEach(() => {
    voicePresence.reset();
    vi.useRealTimers();
  });

  it("keeps a level only while listening", () => {
    voicePresence.setLevel(0.5);
    expect(get(voicePresence).level).toBe(0);
    voicePresence.setListening(true);
    voicePresence.setLevel(1.7);
    expect(get(voicePresence).level).toBe(1);
    voicePresence.setListening(false);
    expect(get(voicePresence).level).toBe(0);
  });

  it("marks heard for a moment and ends listening with it", () => {
    vi.useFakeTimers();
    voicePresence.setListening(true);
    voicePresence.markHeard();
    expect(get(voicePresence)).toMatchObject({ listening: false, heard: true });
    vi.advanceTimersByTime(HEARD_MS - 1);
    expect(get(voicePresence).heard).toBe(true);
    vi.advanceTimersByTime(1);
    expect(get(voicePresence).heard).toBe(false);
  });
});
