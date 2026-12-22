<script lang="ts" module>
  /** Nodes in proportion to the window's area, so near nodes are linked at every size: 24 at about 900 by 600, up
   * to 44 from about 1200 by 900. Counted when the size changes, never per frame. */
  const MIN_NODES = 24;
  const MAX_NODES = 44;
  const AREA_PER_NODE = (900 * 600) / MIN_NODES;

  export function nodeCount(width: number, height: number): number {
    return Math.max(MIN_NODES, Math.min(MAX_NODES, Math.round((width * height) / AREA_PER_NODE)));
  }
</script>

<script lang="ts">
  /**
   * NeuralBackground: the node network and hex grid behind the conversation. At rest it is one still frame and no
   * frame loop runs. It comes alive only while Heliox is listening, has just heard you, is working or is speaking,
   * with its speed and brightness tied to that state (and to your voice while listening), then settles and stops.
   * While Heliox waits on you it stays still, so nothing competes with your decision. Nothing runs while the window
   * is hidden, and with reduced motion it stays still and the presence line alone carries the state.
   */
  import { onDestroy, onMount } from "svelte";
  import { voicePresence, type PresenceState } from "../stores/presence";
  import { presence } from "../stores/presenceNow";
  import { FrameLoop, pageVisible, reducedMotion, tokenRgb } from "../utils/motion";

  let gridEl: HTMLCanvasElement | undefined = $state();
  let nodesEl: HTMLCanvasElement | undefined = $state();

  interface Node {
    x: number;
    y: number;
    vx: number;
    vy: number;
    radius: number;
    pulse: number;
    pulseSpeed: number;
  }

  /** Links are drawn between nodes nearer than this; no per-node gradient, so a frame stays cheap without a GPU. */
  const CONNECTION_DIST = 150;
  /** How quickly the network eases into a state and out of it: out of a state it is still within about half a second. */
  const EASE_MS = 160;
  let nodes: Node[] = [];
  let colour = "95, 214, 234";
  /** 0 at rest, up to 1 while working; eased towards the state's target each frame. */
  let intensity = 0;

  function targetFor(state: PresenceState, level: number): number {
    if (state === "working" || state === "heard") return 1;
    if (state === "speaking") return 0.6;
    if (state === "listening") return 0.35 + 0.65 * level;
    return 0; // idle, and waiting on you
  }

  let target = $derived(targetFor($presence, $voicePresence.level));
  let mayMove = $derived($pageVisible && !$reducedMotion);

  function initNodes(w: number, h: number) {
    nodes = [];
    for (let i = 0, count = nodeCount(w, h); i < count; i++) {
      nodes.push({
        x: Math.random() * w,
        y: Math.random() * h,
        vx: (Math.random() - 0.5) * 0.3,
        vy: (Math.random() - 0.5) * 0.3,
        radius: 1 + Math.random() * 1.5,
        pulse: Math.random() * Math.PI * 2,
        pulseSpeed: 0.02 + Math.random() * 0.02,
      });
    }
  }

  /** Moves the nodes by one frame's worth of the current intensity. */
  function advance(dt: number) {
    if (!nodesEl) return;
    const w = nodesEl.width;
    const h = nodesEl.height;
    const speed = intensity * (dt / 16);
    for (const node of nodes) {
      node.x += node.vx * speed * 2;
      node.y += node.vy * speed * 2;
      node.pulse += node.pulseSpeed * speed;
      if (node.x < 0 || node.x > w) node.vx *= -1;
      if (node.y < 0 || node.y > h) node.vy *= -1;
      node.x = Math.max(0, Math.min(w, node.x));
      node.y = Math.max(0, Math.min(h, node.y));
    }
  }

  function drawNodes() {
    const ctx = nodesEl?.getContext("2d");
    if (!nodesEl || !ctx) return;
    const w = nodesEl.width;
    const h = nodesEl.height;
    ctx.clearRect(0, 0, w, h);
    const lift = 0.5 + 0.5 * intensity;

    // Faint but visible in the still frame: the links are what make it a network rather than dust.
    ctx.lineWidth = 0.75;
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const dx = nodes[i].x - nodes[j].x;
        const dy = nodes[i].y - nodes[j].y;
        const distSq = dx * dx + dy * dy;
        if (distSq >= CONNECTION_DIST * CONNECTION_DIST) continue;
        const alpha = (1 - Math.sqrt(distSq) / CONNECTION_DIST) * 0.32 * lift;
        ctx.strokeStyle = `rgba(${colour}, ${alpha})`;
        ctx.beginPath();
        ctx.moveTo(nodes[i].x, nodes[i].y);
        ctx.lineTo(nodes[j].x, nodes[j].y);
        ctx.stroke();
      }
    }

    for (const node of nodes) {
      const pulseSize = Math.sin(node.pulse) * 0.5 + 0.5;
      const r = node.radius + pulseSize * 0.8;
      ctx.fillStyle = `rgba(${colour}, ${(0.06 + pulseSize * 0.04) * lift})`;
      ctx.beginPath();
      ctx.arc(node.x, node.y, r * 2.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = `rgba(${colour}, ${(0.3 + pulseSize * 0.3) * lift})`;
      ctx.beginPath();
      ctx.arc(node.x, node.y, r, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  /** The hex grid never moves: it is drawn on its own canvas when the size or the theme changes, never per frame. */
  function drawGrid() {
    const ctx = gridEl?.getContext("2d");
    if (!gridEl || !ctx) return;
    const w = gridEl.width;
    const h = gridEl.height;
    const size = 40;
    const sqrt3 = Math.sqrt(3);
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = `rgba(${colour}, 0.015)`;
    ctx.lineWidth = 0.5;
    ctx.beginPath();
    for (let row = -1; row < h / (size * 1.5) + 1; row++) {
      for (let col = -1; col < w / (size * sqrt3) + 1; col++) {
        const x = col * size * sqrt3 + (row % 2 === 0 ? 0 : size * sqrt3 * 0.5);
        const y = row * size * 1.5;
        for (let i = 0; i < 6; i++) {
          const angle = (Math.PI / 3) * i - Math.PI / 6;
          const hx = x + size * Math.cos(angle);
          const hy = y + size * Math.sin(angle);
          if (i === 0) ctx.moveTo(hx, hy);
          else ctx.lineTo(hx, hy);
        }
        ctx.closePath();
      }
    }
    ctx.stroke();
  }

  const loop = new FrameLoop((dt) => {
    const goal = mayMove ? target : 0;
    intensity += (goal - intensity) * (1 - Math.exp(-dt / EASE_MS));
    const settled = goal === 0 && intensity < 0.02;
    if (settled) intensity = 0;
    advance(dt);
    drawNodes();
    return !settled;
  });

  // A state that moves starts the loop; the loop eases out and stops by itself once the state ends.
  $effect(() => {
    if (mayMove && target > 0) loop.start();
    else if (!mayMove) {
      loop.stop();
      intensity = 0;
      drawNodes();
    }
  });

  function resize() {
    for (const canvas of [gridEl, nodesEl]) {
      const parent = canvas?.parentElement;
      if (!canvas || !parent) continue;
      canvas.width = parent.clientWidth;
      canvas.height = parent.clientHeight;
    }
    // A new size that calls for another number of nodes lays them out again; otherwise the same nodes stay.
    if (nodesEl && nodes.length !== nodeCount(nodesEl.width, nodesEl.height)) initNodes(nodesEl.width, nodesEl.height);
    drawGrid();
    drawNodes();
  }

  function retint() {
    colour = tokenRgb("--accent");
    drawGrid();
    drawNodes();
  }

  let themeObserver: MutationObserver | null = null;
  onMount(() => {
    colour = tokenRgb("--accent");
    resize();
    window.addEventListener("resize", resize);
    if (typeof MutationObserver !== "undefined") {
      themeObserver = new MutationObserver(retint);
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    }
  });

  onDestroy(() => {
    loop.stop();
    themeObserver?.disconnect();
    if (typeof window !== "undefined") window.removeEventListener("resize", resize);
  });
</script>

<div class="neural-bg" role="presentation">
  <canvas bind:this={gridEl} class="neural-canvas"></canvas>
  <canvas bind:this={nodesEl} class="neural-canvas"></canvas>
</div>

<style>
  .neural-bg {
    position: absolute;
    inset: 0;
    overflow: hidden;
    pointer-events: none;
    z-index: 0;
  }

  .neural-canvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: block;
  }

  /* The network is a dark-theme effect; on the light theme it reads as dust, so it stays faint. */
  :global(:root.light-mode) .neural-bg {
    opacity: 0.3;
  }
</style>
