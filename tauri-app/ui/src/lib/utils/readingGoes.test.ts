import { describe, expect, it } from "vitest";
import { readingGoes } from "./readingGoes";

describe("where the name and title of the window in front go", () => {
  it.each([
    [{ provider: "ollama" }, "", "goes_here", ""],
    [{ provider: "local" }, "", "goes_here", ""],
    [{ provider: "ollama", cloud_provider: "claude" }, "", "goes_backup", "Anthropic"],
    [{ provider: "ollama" }, "192.0.2.20", "goes_elsewhere", "192.0.2.20"],
    [{ provider: "cloud", cloud_provider: "gemini" }, "", "goes_cloud", "Google"],
    [{ provider: "cloud", cloud_provider: "" }, "", "goes_cloud_unnamed", ""],
    [{ provider: "subscription", subscription_provider: "claude" }, "", "goes_cloud", "Anthropic"],
    [{ provider: "subscription", subscription_provider: "codex" }, "", "goes_cloud", "OpenAI"],
  ])("%o %s", (model, elsewhere, key, where) => {
    expect(readingGoes(model, elsewhere)).toEqual({ key, where });
  });
});
