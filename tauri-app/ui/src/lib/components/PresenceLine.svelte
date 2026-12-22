<script lang="ts">
  /**
   * One 2 px line on the top edge of the composer that says what Heliox is doing with you: listening (its width
   * follows your voice), heard (it draws in to its centre the moment your words arrive, before the spoken hum),
   * working (a short segment sweeps while the task runs, then rests in the centre after 12 s), speaking (it breathes
   * while the voice plays), waiting on you (amber, still). At rest it is invisible and the row's own border shows.
   */
  import { onDestroy } from "svelte";
  import { voicePresence, type PresenceState } from "../stores/presence";
  import { reducedMotion } from "../utils/motion";

  let { mode }: { mode: PresenceState } = $props();

  /** After this long the working sweep stops in the centre; RunStatus shows the elapsed time from then on. */
  const SWEEP_MS = 12_000;

  let lineEl: HTMLDivElement | undefined = $state();
  /** The line's width, read once when heard starts (24 px of it is the centre segment). */
  let width = $state(0);
  let settled = $state(false);
  let settleTimer: ReturnType<typeof setTimeout> | null = null;

  $effect(() => {
    if (mode === "heard") width = lineEl?.clientWidth ?? 0;
  });

  $effect(() => {
    if (settleTimer) clearTimeout(settleTimer);
    settleTimer = null;
    settled = false;
    if (mode === "working") {
      settleTimer = setTimeout(() => {
        settleTimer = null;
        settled = true;
      }, SWEEP_MS);
    }
  });
  onDestroy(() => {
    if (settleTimer) clearTimeout(settleTimer);
  });

  // Listening: the width follows the microphone level. Heard: a 24 px centre segment. With reduced motion the line
  // stays full width and only its colour says the state.
  function lineScale(reduce: boolean, level: number): number {
    if (reduce) return 1;
    if (mode === "listening") return 0.08 + 0.92 * level;
    if (mode === "heard") return width > 0 ? Math.min(1, 24 / width) : 0.04;
    return 1;
  }
  let scale = $derived(lineScale($reducedMotion, $voicePresence.level));
</script>

<div
  class="presence-line {mode}"
  class:settled
  bind:this={lineEl}
  aria-hidden="true"
  data-testid="presence-line"
  data-state={mode}
>
  {#if mode === "working"}
    <span class="segment"></span>
  {:else}
    <span class="bar" style:transform="scaleX({scale})"></span>
  {/if}
</div>

<style>
  .presence-line {
    position: absolute;
    top: -1px;
    left: 0;
    right: 0;
    height: var(--rule);
    overflow: hidden;
    pointer-events: none;
    opacity: 1;
  }

  /* At rest the row's 1 px border is the line, exactly as before. */
  .presence-line.idle {
    opacity: 0;
  }

  .bar,
  .segment {
    position: absolute;
    top: 0;
    bottom: 0;
    background: var(--accent);
    will-change: transform;
  }

  .bar {
    left: 0;
    right: 0;
    transform-origin: 50% 50%;
    transition:
      transform var(--dur) var(--ease-out),
      background-color var(--dur) ease,
      opacity var(--dur) ease;
  }

  /* The level arrives every frame, already smoothed: no transition, or the line would lag the voice. */
  .listening .bar {
    transition: background-color var(--dur) ease;
  }

  .waiting .bar {
    background: var(--warning);
  }

  .speaking .bar {
    animation: speak-breath 1.6s var(--ease-in-out) infinite alternate;
  }

  .segment {
    left: 0;
    width: 20%;
    opacity: 0.7;
    animation: sweep 1.4s var(--ease-in-out) infinite alternate;
  }

  /* A long task stops pulsing at the person: the segment rests in the centre. */
  .settled .segment {
    animation: none;
    transform: translateX(200%);
  }

  @keyframes sweep {
    from {
      transform: translateX(0);
    }
    to {
      transform: translateX(400%);
    }
  }

  @keyframes speak-breath {
    from {
      opacity: 0.55;
    }
    to {
      opacity: 1;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .bar {
      transition: none;
    }

    .speaking .bar {
      animation: none;
    }

    .segment {
      animation: none;
      transform: translateX(200%);
    }
  }
</style>
