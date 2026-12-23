<script lang="ts">
  // Settings: whether Heliox asks when a request fits several files, folders or triggers (conversation.ask_when_unsure,
  // pilot.agents.clarify), and how often it asked. Approvals are the same either way.
  import { onMount } from "svelte";
  import { call } from "../api/daemon";
  import { settings } from "../stores/settings";

  type Counts = {
    since?: string;
    plans?: number;
    asked?: number;
    answered?: number;
    dropped?: number;
    moved_on?: number;
    unanswered?: number;
  };

  let note = $state("");
  let busy = $state(false);
  let counts = $state<Counts | null>(null);
  const on = $derived(($settings.conversation?.ask_when_unsure ?? true) === true);

  onMount(async () => {
    try {
      counts = ((await call("question_counts")) as { question_counts?: Counts } | undefined)?.question_counts ?? null;
    } catch {
      counts = null; // an older daemon, or no answer: the switch works without the numbers
    }
  });

  function day(value: string | undefined): string {
    const parsed = new Date(`${value}T12:00:00`);
    return Number.isNaN(parsed.getTime())
      ? ""
      : parsed.toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
  }

  async function choose(value: boolean) {
    busy = true;
    note = "";
    try {
      const result = await settings.updateSectionDetailed("conversation", { ask_when_unsure: value });
      note = result.ok ? "" : result.message || "Not changed.";
    } finally {
      busy = false;
    }
  }
</script>

<div class="setting-row" data-testid="ask-when-unsure">
  <div class="setting-info">
    <span class="setting-label">Ask when unsure</span>
    <span class="setting-desc">
      When your request fits two to four files, folders or triggers equally well and picking the wrong one would matter,
      Heliox asks which one you mean and does nothing until you answer. Off: it goes on with its best match. Steps that
      need your approval ask for it either way.
    </span>
    {#if counts}
      <span class="setting-desc">
        Since {day(counts.since)}: questions asked {counts.asked ?? 0}, plans made {counts.plans ?? 0}. Answered: {counts.answered ??
          0}. Dropped: {counts.dropped ?? 0}. Left for another request: {counts.moved_on ?? 0}. No answer: {counts.unanswered ??
          0}. Only these numbers are kept, on this computer.
      </span>
    {/if}
    {#if note}<span class="setting-desc" aria-live="polite">{note}</span>{/if}
  </div>
  <button
    type="button"
    class="toggle"
    class:active={on}
    disabled={busy}
    onclick={() => choose(!on)}
    aria-pressed={on}
    aria-label="Ask when unsure"
    title="Ask when unsure"
  >
    <span class="toggle-knob"></span>
  </button>
</div>
