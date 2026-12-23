<script lang="ts">
  /**
   * The one question Heliox waits on when a request fits several things ("Which report do you mean, ...?"), at the end
   * of the conversation, with a button for each. Typing or saying the answer works as well. A button chooses; it never
   * approves: a step that needs approval still shows its card. The keyboard focus is left where it is, and a screen
   * reader is told the question and every choice once.
   */
  import { onMount, tick } from "svelte";
  import { _ } from "svelte-i18n";
  import { session, type OpenQuestion } from "../stores/session";

  let { question }: { question: OpenQuestion } = $props();

  const titleId = $props.id();
  /** The question is usually the reply just above; it is repeated only when it is not (a window opened later). */
  let repeats = $derived($session.messages.at(-1)?.text === question.text);
  let announced = $state("");

  onMount(async () => {
    await tick(); // a live region is read when its text changes, not when it appears
    const choices = question.candidates.map((choice) => [choice.label, choice.detail].filter(Boolean).join(", "));
    announced = `${question.text} ${$_("question.choices")} ${choices.join("; ")}.`;
  });
</script>

<div class="question" role="group" aria-labelledby={titleId} data-testid="question-card">
  <p id={titleId} class:sr-only={repeats}>{question.text}</p>
  <p class="sr-only" role="status" aria-live="polite">{announced}</p>
  <div class="choices">
    {#each question.candidates as choice (choice.index)}
      <button
        type="button"
        disabled={$session.loading || !$session.daemonConnected}
        onclick={() => void session.answerQuestion(choice)}
      >
        <span class="label">{choice.label}</span>
        {#if choice.detail}<span class="detail">{choice.detail}</span>{/if}
      </button>
    {/each}
  </div>
  <p class="hint">{$_("question.hint")}</p>
</div>

<style>
  .question {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 8px 16px 16px;
  }

  p {
    margin: 0;
  }

  .choices {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  button {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    max-width: 100%;
    padding: 8px 12px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--bg-secondary);
    color: var(--text-primary);
    font: inherit;
    text-align: left;
    overflow-wrap: anywhere;
    cursor: pointer;
  }

  button:hover:not(:disabled) {
    border-color: var(--accent);
  }

  button:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  button:disabled {
    opacity: 0.6;
    cursor: default;
  }

  .detail,
  .hint {
    color: var(--text-secondary);
    font-size: 12px;
  }
</style>
