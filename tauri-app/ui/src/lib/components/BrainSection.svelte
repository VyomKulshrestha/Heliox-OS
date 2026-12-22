<script lang="ts" module>
  /** The figure's traces: each a sum of three sines whose periods divide the 280 px frame, so two copies side by side
   * drift seamlessly. Fixed constants, no randomness: it is an illustration, never a reading. */
  const FRAME_W = 280;
  const FRAME_H = 96;
  const TRACES: Array<{ y: number; parts: Array<[amplitude: number, cycles: number, phase: number]> }> = [
    {
      y: 22,
      parts: [
        [4, 2, 0.3],
        [2.2, 7, 1.1],
        [1.1, 19, 2.4],
      ],
    },
    {
      y: 42,
      parts: [
        [5, 3, 1.7],
        [2.6, 9, 0.2],
        [1.2, 23, 0.9],
      ],
    },
    {
      y: 62,
      parts: [
        [3.6, 1, 2.2],
        [2, 6, 2.9],
        [1.3, 17, 0.5],
      ],
    },
    {
      y: 80,
      parts: [
        [4.2, 4, 0.8],
        [1.8, 11, 1.9],
        [0.9, 29, 1.4],
      ],
    },
  ];

  function tracePath({ y, parts }: (typeof TRACES)[number]): string {
    const points: string[] = [];
    for (let x = 0; x <= FRAME_W * 2; x += 2) {
      const value = parts.reduce(
        (sum, [amplitude, cycles, phase]) => sum + amplitude * Math.sin((2 * Math.PI * cycles * x) / FRAME_W + phase),
        0,
      );
      points.push(`${x === 0 ? "M" : "L"}${x} ${(y + value).toFixed(2)}`);
    }
    return points.join(" ");
  }

  const PATHS = TRACES.map(tracePath);

  type Software = "works" | "built" | "not_built";
  type Headset = "not_needed" | "waiting" | "not_started" | "safety_review";
  /** The roadmap in docs/NEURAL_INTENT.md, N0 to N5. */
  const STAGES: Array<{ id: string; software: Software; headset: Headset }> = [
    { id: "n0", software: "works", headset: "not_needed" },
    { id: "n1", software: "built", headset: "waiting" },
    { id: "n2", software: "built", headset: "waiting" },
    { id: "n3", software: "built", headset: "waiting" },
    { id: "n4", software: "not_built", headset: "not_started" },
    { id: "n5", software: "not_built", headset: "safety_review" },
  ];

  const PLAN_URL = "https://github.com/VyomKulshrestha/Heliox-OS/blob/main/docs/NEURAL_INTENT.md";
  const SPONSORING_URL = "https://github.com/VyomKulshrestha/Heliox-OS/blob/main/docs/SPONSORING.md";
</script>

<script lang="ts">
  /**
   * Settings, Brain interface: what Heliox can already do with brain signals, in software, and what waits for a
   * headset. Nothing here can turn brain control on, records anything or sends anything. The research panel
   * (NeuralControlPanel) is kept, unchanged, behind the closed "Research controls" disclosure: it loads and starts
   * asking the daemon for its status only when opened.
   */
  import { onDestroy, onMount, type Component } from "svelte";
  import { _ } from "svelte-i18n";
  import heliosMark from "../../assets/heliox-mark.webp";
  import { pageVisible, reducedMotion } from "../utils/motion";

  const disclosureId = $props.id();

  let researchOpen = $state(false);
  let Research: Component | null = $state(null);
  let researchFailed = $state(false);
  let figureEl: SVGSVGElement | undefined = $state();
  let onScreen = $state(false);
  let drifting = $derived(onScreen && $pageVisible && !$reducedMotion);

  async function toggleResearch() {
    researchOpen = !researchOpen;
    if (researchOpen && !Research) {
      try {
        Research = (await import("./NeuralControlPanel.svelte")).default;
      } catch {
        researchFailed = true;
      }
    }
  }

  // The traces drift only while the figure is on screen and the window is shown; otherwise the animation is paused.
  let observer: IntersectionObserver | null = null;
  onMount(() => {
    if (typeof IntersectionObserver === "undefined" || !figureEl) return;
    observer = new IntersectionObserver((entries) => (onScreen = entries.some((entry) => entry.isIntersecting)));
    observer.observe(figureEl);
  });
  onDestroy(() => observer?.disconnect());

  const SOFTWARE_KEY: Record<Software, string> = {
    works: "brain.status_works",
    built: "brain.status_built",
    not_built: "brain.status_not_built",
  };
  const HEADSET_KEY: Record<Headset, string> = {
    not_needed: "brain.status_not_needed",
    waiting: "brain.status_waiting",
    not_started: "brain.status_not_started",
    safety_review: "brain.status_safety_review",
  };
  /** A filled mint lamp for what works, an amber ring for what waits for a headset, a grey ring for the rest. */
  function lamp(status: Software | Headset): "on" | "waiting" | "off" | "none" {
    if (status === "works" || status === "built") return "on";
    if (status === "waiting") return "waiting";
    if (status === "not_needed") return "none";
    return "off";
  }
</script>

{#snippet status(key: string, kind: "on" | "waiting" | "off" | "none")}
  <span class="status">
    {#if kind !== "none"}<span class="lamp {kind}" aria-hidden="true"></span>{/if}
    <span class:muted={kind === "none"}>{$_(key)}</span>
  </span>
{/snippet}

<div class="brain" id="brain-interface" data-testid="brain-section">
  <header class="brain-head">
    <img class="brain-mark" src={heliosMark} alt="" width="28" height="28" />
    <h3 class="brain-title">{$_("brain.title")}</h3>
    <span class="pill">{$_("brain.pill")}</span>
  </header>

  <div class="brain-intro">
    <div class="brain-words">
      <p class="lead">{$_("brain.lead")}</p>
      <p class="will">{$_("brain.will")}</p>
    </div>
    <figure class="figure" data-testid="brain-figure">
      <svg
        bind:this={figureEl}
        viewBox="0 0 {FRAME_W} {FRAME_H}"
        width="100%"
        preserveAspectRatio="none"
        role="img"
        aria-label={$_("brain.figure_label")}
      >
        <g class="traces" class:drifting>
          {#each PATHS as d, i (i)}
            <path class="trace" class:accent={i === 1} {d} />
          {/each}
        </g>
      </svg>
      <figcaption class="figure-label">{$_("brain.figure_label")}</figcaption>
    </figure>
  </div>

  <table class="stages">
    <thead>
      <tr>
        <th scope="col">{$_("brain.col_stage")}</th>
        <th scope="col">{$_("brain.col_software")}</th>
        <th scope="col">{$_("brain.col_headset")}</th>
      </tr>
    </thead>
    <tbody>
      {#each STAGES as stage (stage.id)}
        <tr data-stage={stage.id}>
          <th scope="row">{$_(`brain.stage_${stage.id}`)}</th>
          <td>{@render status(SOFTWARE_KEY[stage.software], lamp(stage.software))}</td>
          <td>{@render status(HEADSET_KEY[stage.headset], lamp(stage.headset))}</td>
        </tr>
      {/each}
    </tbody>
  </table>

  <p class="next">{$_("brain.next")}</p>
  <p class="privacy">{$_("brain.privacy")}</p>

  <div class="setting-row">
    <div class="setting-info">
      <span class="setting-label">{$_("brain.links_label")}</span>
      <span class="setting-desc">{$_("brain.links_desc")}</span>
    </div>
    <span class="links">
      <a href={PLAN_URL}>{$_("brain.read_plan")}</a>
      <a href={SPONSORING_URL}>{$_("brain.how_paid")}</a>
    </span>
  </div>

  <div class="setting-row">
    <div class="setting-info">
      <span class="setting-label">{$_("brain.research")}</span>
      <span class="setting-desc">{$_("brain.research_hint")}</span>
    </div>
    <button
      type="button"
      class="disclosure"
      aria-expanded={researchOpen}
      aria-controls={disclosureId}
      onclick={toggleResearch}
    >
      {researchOpen ? $_("brain.research_close") : $_("brain.research_open")}
    </button>
  </div>
  {#if researchOpen}
    <div class="research" id={disclosureId} data-testid="brain-research">
      {#if Research}
        <Research />
      {:else if researchFailed}
        <p class="research-failed">{$_("brain.research_failed")}</p>
      {/if}
    </div>
  {/if}
</div>

<style>
  .brain {
    display: grid;
  }

  .brain-head {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 12px 14px 8px;
  }

  .brain-mark {
    width: 28px;
    height: 28px;
    flex: none;
  }

  .brain-title {
    flex: 1;
    margin: 0;
    font-family: var(--font-display);
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text-primary);
  }

  .pill {
    flex: none;
    padding: 2px 9px;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--warning);
    border: 1px solid color-mix(in srgb, var(--warning) 45%, transparent);
    border-radius: var(--radius-pill);
  }

  .brain-intro {
    display: grid;
    gap: 12px;
    padding: 0 14px 12px;
  }

  @media (min-width: 880px) {
    .brain-intro {
      grid-template-columns: 1fr 280px;
      align-items: start;
    }
  }

  .lead,
  .will,
  .next,
  .privacy {
    margin: 0;
    max-width: 72ch;
    font-size: var(--text-base);
    line-height: 1.55;
  }

  .lead {
    color: var(--text-primary);
  }

  .will {
    margin-top: 6px;
    color: var(--text-secondary);
  }

  .figure {
    position: relative;
    margin: 0;
    overflow: hidden;
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  .figure svg {
    display: block;
    height: 96px;
  }

  .figure-label {
    position: absolute;
    top: 5px;
    left: 8px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .trace {
    fill: none;
    stroke: var(--text-muted);
    stroke-opacity: 0.5;
    stroke-width: 1.25;
    vector-effect: non-scaling-stroke;
  }

  .trace.accent {
    stroke: var(--accent);
    stroke-opacity: 0.8;
  }

  .traces {
    animation: drift 14s linear infinite paused;
  }

  .traces.drifting {
    animation-play-state: running;
  }

  @keyframes drift {
    from {
      transform: translateX(0);
    }
    to {
      transform: translateX(-280px);
    }
  }

  .stages {
    margin: 0 14px 12px;
    width: calc(100% - 28px);
    border-collapse: collapse;
    font-size: var(--text-sm);
  }

  .stages th,
  .stages td {
    padding: 6px 8px 6px 0;
    text-align: left;
    vertical-align: top;
    border-bottom: 1px solid var(--border);
  }

  .stages thead th {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
  }

  .stages tbody th {
    font-weight: 500;
    color: var(--text-primary);
  }

  .stages td {
    white-space: nowrap;
    color: var(--text-secondary);
  }

  .status {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }

  .muted {
    color: var(--text-muted);
  }

  .lamp {
    width: 10px;
    height: 10px;
    flex: none;
    border-radius: 50%;
    border: 1.5px solid var(--text-muted);
  }

  .lamp.on {
    background: var(--success);
    border-color: var(--success);
  }

  .lamp.waiting {
    border-color: var(--warning);
  }

  .next {
    padding: 0 14px;
    color: var(--text-primary);
  }

  .privacy {
    padding: 8px 14px 12px;
    color: var(--text-secondary);
  }

  .links {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: var(--text-sm);
  }

  .links a {
    color: var(--accent);
  }

  .disclosure {
    padding: 5px 12px;
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--text-primary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    transition: background var(--dur-fast) ease;
  }

  .disclosure:hover {
    background: var(--bg-hover);
  }

  .research {
    border-top: 1px solid var(--border);
  }

  .research-failed {
    margin: 0;
    padding: 10px 14px;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  @media (prefers-reduced-motion: reduce) {
    .traces,
    .traces.drifting {
      animation: none;
    }
  }
</style>
