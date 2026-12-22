import { describe, expect, it } from "vitest";
import { nodeCount } from "./NeuralBackground.svelte";

describe("NeuralBackground node count", () => {
  it("follows the window's area between 24 and 44 nodes", () => {
    expect(nodeCount(700, 500)).toBe(24);
    expect(nodeCount(900, 600)).toBe(24);
    expect(nodeCount(1100, 700)).toBe(34);
    expect(nodeCount(1440, 900)).toBe(44);
    expect(nodeCount(2560, 1440)).toBe(44);
  });
});
