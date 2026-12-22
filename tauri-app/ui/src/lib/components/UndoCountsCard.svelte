<script lang="ts">
  /**
   * After an undo: the count as a reading ("60 of 60 changes put back") and one bar in up to four colours, the
   * changes put back (mint), left alone because they changed since (grey), failed while being put back (red) and
   * what undo cannot put back, which stays (amber), widths in proportion. The total counts every change the task
   * made, so a task that left something never reads N of N or draws a full mint bar. Under it, one line in the
   * warning tone for each kind of change that was left. A card that arrives now draws its bar once; with reduced
   * motion, or restored from history, it is there at once.
   */
  import { _ } from "svelte-i18n";
  import { undoSentences, undoTotal, type UndoCounts } from "../utils/undoSentences";

  let { counts, fresh = false }: { counts: UndoCounts; fresh?: boolean } = $props();

  let total = $derived(undoTotal(counts));
  let segments = $derived(
    [
      { kind: "back", count: counts.undone },
      { kind: "left", count: counts.skipped },
      { kind: "failed", count: counts.failed },
      { kind: "stays", count: counts.notUndoable ?? 0 },
    ].filter((segment) => segment.count > 0),
  );
  let notes = $derived(undoSentences(counts).notes);
</script>

<section class="undo-card" class:fresh aria-label={$_("undo.counts_label")} data-testid="undo-counts">
  <p class="undo-count">
    <span class="undo-number">{$_("undo.counts_line", { values: { undone: counts.undone, total } })}</span>
    <span class="undo-what">{$_("undo.counts_what", { values: { total } })}</span>
  </p>
  {#if segments.length}
    <div class="undo-bar" aria-hidden="true">
      {#each segments as segment (segment.kind)}
        <span class="undo-segment {segment.kind}" style:flex-grow={segment.count} data-kind={segment.kind}></span>
      {/each}
    </div>
  {/if}
  {#each notes as note (note)}
    <p class="undo-note">{note}</p>
  {/each}
</section>

<style>
  .undo-card {
    display: grid;
    gap: 6px;
    padding: 10px 40px 12px 12px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }

  .undo-count {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 8px;
  }

  .undo-number {
    font-family: var(--font-mono);
    font-size: var(--text-xl);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    color: var(--text-primary);
  }

  .undo-what {
    font-size: var(--text-base);
    color: var(--text-secondary);
  }

  .undo-bar {
    display: flex;
    gap: 2px;
    height: 4px;
  }

  .undo-segment {
    flex-basis: 0;
    border-radius: 1px;
    transform-origin: 0 50%;
  }

  .undo-segment.back {
    background: var(--success);
  }

  .undo-segment.left {
    background: var(--text-muted);
  }

  .undo-segment.failed {
    background: var(--danger);
  }

  .undo-segment.stays {
    background: var(--warning);
  }

  .fresh .undo-segment {
    animation: segment-draw var(--dur-draw) var(--ease-out) both;
  }

  .undo-note {
    font-size: var(--text-base);
    line-height: 1.5;
    color: var(--warning);
  }

  @keyframes segment-draw {
    from {
      transform: scaleX(0);
    }
    to {
      transform: scaleX(1);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .fresh .undo-segment {
      animation: none;
    }
  }
</style>
