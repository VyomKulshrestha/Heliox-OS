/**
 * Where the name and title of the window in front go when Heliox reads them by itself, for the model this person uses.
 * They are part of the request the model plans from, so they go wherever the model is. "Stays on this computer" is said
 * only when no request can leave it: a model on this computer, and no cloud provider set that would answer in its place.
 */
type ModelChoice = {
  provider?: string;
  cloud_provider?: string;
  subscription_provider?: string;
};

const NAMES: Record<string, string> = {
  openai: "OpenAI",
  openrouter: "OpenRouter",
  claude: "Anthropic",
  gemini: "Google",
  meta: "Meta",
};

/** The message's key under `live_access`, and the name in it. `elsewhere`: the host of a model on another computer. */
export function readingGoes(model: ModelChoice, elsewhere = ""): { key: string; where: string } {
  const cloud = model.cloud_provider ?? "";
  if (model.provider === "ollama" || model.provider === "local") {
    if (elsewhere) return { key: "goes_elsewhere", where: elsewhere };
    return cloud ? { key: "goes_backup", where: NAMES[cloud] ?? cloud } : { key: "goes_here", where: "" };
  }
  if (model.provider === "subscription")
    return { key: "goes_cloud", where: model.subscription_provider === "claude" ? "Anthropic" : "OpenAI" };
  return cloud ? { key: "goes_cloud", where: NAMES[cloud] ?? cloud } : { key: "goes_cloud_unnamed", where: "" };
}
