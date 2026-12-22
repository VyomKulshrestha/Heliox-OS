<script lang="ts">
  /**
   * The approval card's go or no-go strip: the three reviewers side by side, each answering in one word, left to
   * right, like consoles polled before a launch. A 2 px bar over each cell carries the verdict's colour. A reviewer
   * that did not run is quiet: a muted bar, and why in a few words ("Not needed", "Off") when the daemon said why;
   * one that failed to run has a dashed amber bar. Its full reason is in the cell's title. Under the strip, one line
   * counts the answers. On open the bars draw in order (0.42 s in all); the buttons never wait for them.
   */
  import { _ } from "svelte-i18n";
  import { notRunLine, summarisePoll, type PollCell, type Verdict } from "../utils/reviewPoll";

  let { cells }: { cells: PollCell[] } = $props();

  let summary = $derived(summarisePoll(cells));
  let total = $derived(cells.length);

  const VERDICT_KEY: Record<Verdict, string> = {
    clear: "confirm.verdict_clear",
    flagged: "confirm.verdict_flagged",
    stopped: "confirm.verdict_stopped",
    did_not_run: "confirm.verdict_did_not_run",
  };

  let summaryText = $derived.by(() => {
    const { ran, raised } = summary;
    if (!ran) return notRunLine(cells) ?? $_("confirm.poll_none");
    const values = { ran, raised, total };
    if (ran === total) return raised ? $_("confirm.poll_raised", { values }) : $_("confirm.poll_clear", { values });
    return raised ? $_("confirm.poll_raised_some", { values }) : $_("confirm.poll_clear_some", { values });
  });
</script>

<div class="review-poll" data-testid="review-poll" data-worst={summary.worst}>
  <ul class="poll" aria-label={$_("confirm.poll_label")}>
    {#each cells as cell, i (cell.name)}
      <li
        class="cell {cell.verdict}"
        class:failed={cell.failed}
        style:--order={i}
        title={cell.reason}
        data-verdict={cell.verdict}
      >
        <span class="bar" aria-hidden="true"></span>
        <span class="name">{cell.name}</span>
        <span class="verdict">{cell.why ?? $_(VERDICT_KEY[cell.verdict])}</span>
        {#if cell.whyDetail}<span class="why-detail">{cell.whyDetail}</span>{/if}
        <span class="sr-only">. {cell.reason}</span>
      </li>
    {/each}
  </ul>
  <p class="summary">{summaryText}</p>
</div>

<style>
  .review-poll {
    margin: 0 0 14px;
  }

  .poll {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 1px;
    margin: 0;
    padding: 0;
    overflow: hidden;
    list-style: none;
    background: var(--border);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }

  .cell {
    position: relative;
    display: grid;
    align-content: start;
    gap: 2px;
    min-height: 60px;
    padding: 10px 12px;
    background: var(--bg-tertiary);
  }

  .bar {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: var(--rule);
    background: var(--verdict-colour);
    transform-origin: 0 50%;
    animation: draw var(--dur-draw) var(--ease-out) calc(var(--order) * var(--stagger)) both;
  }

  .name {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .verdict {
    font-family: var(--font-display);
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--verdict-colour);
    animation: answer var(--dur-fast) ease-out calc(var(--order) * var(--stagger) + var(--dur-draw)) both;
  }

  .clear {
    --verdict-colour: var(--success);
  }

  .flagged {
    --verdict-colour: var(--warning);
  }

  .stopped {
    --verdict-colour: var(--danger);
  }

  /* Did not run, for a stated reason: quiet, a muted bar and a muted word. */
  .did_not_run {
    --verdict-colour: var(--text-muted);
  }

  .did_not_run .bar {
    background: var(--border);
  }

  .did_not_run .verdict {
    font-weight: 500;
  }

  .why-detail {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  /* Did not run because it failed: the person checks the plan themselves. */
  .did_not_run.failed {
    --verdict-colour: var(--warning);
  }

  .did_not_run.failed .bar {
    background: none;
    border-top: var(--rule) dashed var(--warning);
  }

  .summary {
    margin: 6px 0 0;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
  }

  @keyframes draw {
    from {
      transform: scaleX(0);
    }
    to {
      transform: scaleX(1);
    }
  }

  @keyframes answer {
    from {
      opacity: 0;
    }
    to {
      opacity: 1;
    }
  }

  /* Everything in its final state from the first frame. */
  @media (prefers-reduced-motion: reduce) {
    .bar,
    .verdict {
      animation: none;
    }
  }

  @media (max-width: 460px) {
    .poll {
      grid-template-columns: 1fr;
    }

    .cell {
      min-height: 0;
    }
  }
</style>
