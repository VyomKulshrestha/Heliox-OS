<script lang="ts" module>
  /** What the daemon says when speech recognition stopped (pilot.system.asr_process Recognisers.status): the sentence,
   * what happened, and what to try. */
  export type StoppedRecogniser = { message: string; detail: string; advice: string };

  export function stoppedRecogniser(value: unknown): StoppedRecogniser | null {
    const found = (value ?? {}) as Record<string, unknown>;
    const message = String(found.message ?? "");
    if (!message || found.stopped === false) return null;
    return { message, detail: String(found.detail ?? ""), advice: String(found.advice ?? "") };
  }
</script>

<script lang="ts">
  // Shown in the voice bar and in Settings, Voice while speech recognition is stopped. Nothing starts it again but this
  // button (or a new version of its packages).
  import { call } from "../api/daemon";

  let { stopped }: { stopped: StoppedRecogniser } = $props();
  let busy = $state(false);
  let note = $state("");

  async function tryAgain() {
    busy = true;
    note = "";
    try {
      const result = await call<{ message?: string }>("voice_recogniser_retry");
      note = result?.message ?? "";
    } catch {
      note = "Heliox did not answer. Try again in a moment.";
    } finally {
      busy = false;
    }
  }
</script>

<div class="stopped" data-testid="recogniser-stopped">
  <span>{stopped.message}</span>
  <details>
    <summary>What happened and what to try</summary>
    <p>{stopped.detail}</p>
    <p>{stopped.advice}</p>
  </details>
  <button type="button" onclick={tryAgain} disabled={busy}>Try again</button>
  {#if note}<span class="note" role="status">{note}</span>{/if}
</div>

<style>
  .stopped {
    font-size: var(--text-xs);
    color: var(--text-primary);
    line-height: 1.45;
  }
  summary {
    margin-top: 4px;
    cursor: pointer;
    color: var(--text-secondary);
  }
  p {
    margin: 4px 0 0;
    color: var(--text-secondary);
    overflow-wrap: anywhere;
  }
  button {
    margin-top: 6px;
    padding: 0.15rem 0.5rem;
    border: 1px solid var(--accent, currentColor);
    border-radius: 6px;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  .note {
    margin-left: 6px;
    color: var(--text-secondary);
  }
</style>
