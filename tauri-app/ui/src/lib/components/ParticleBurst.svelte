<script lang="ts">
  /**
   * ParticleBurst: a short burst over the window when something happens (a result, an error, a recognised gesture).
   * A frame loop runs only for the life of a burst, about a second, and the canvas is cleared when it ends. Nothing
   * bursts while the window is hidden or with reduced motion.
   */
  import { onDestroy } from "svelte";
  import { get } from "svelte/store";
  import { FrameLoop, pageVisible, reducedMotion, tokenRgb } from "../utils/motion";

  let canvasEl: HTMLCanvasElement | undefined = $state();

  interface Particle {
    x: number;
    y: number;
    vx: number;
    vy: number;
    life: number;
    maxLife: number;
    size: number;
    colour: string;
  }

  let particles: Particle[] = [];

  function mayBurst(): boolean {
    return Boolean(canvasEl) && get(pageVisible) && !get(reducedMotion);
  }

  function fitCanvas() {
    if (!canvasEl) return;
    const width = window.innerWidth;
    const height = window.innerHeight;
    if (canvasEl.width !== width) canvasEl.width = width;
    if (canvasEl.height !== height) canvasEl.height = height;
  }

  const loop = new FrameLoop((dt) => {
    const ctx = canvasEl?.getContext("2d");
    if (!canvasEl || !ctx) return false;
    ctx.clearRect(0, 0, canvasEl.width, canvasEl.height);
    const step = dt / 16;
    particles = particles.filter((p) => {
      p.x += p.vx * step;
      p.y += p.vy * step;
      p.vy += 0.05 * step;
      p.vx *= 0.98;
      p.vy *= 0.98;
      p.life += step;
      const progress = p.life / p.maxLife;
      if (progress >= 1) return false;
      ctx.fillStyle = `rgba(${p.colour}, ${1 - progress})`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.size * (1 - progress * 0.5), 0, Math.PI * 2);
      ctx.fill();
      return true;
    });
    return particles.length > 0;
  });

  export function burst(x: number, y: number, config: { count?: number; colour?: string; spread?: number } = {}) {
    if (!mayBurst()) return;
    const { count = 20, colour = tokenRgb("--accent"), spread = 4 } = config;
    fitCanvas();
    for (let i = 0; i < count; i++) {
      const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.5;
      const speed = spread * (0.3 + Math.random() * 0.7);
      particles.push({
        x,
        y,
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed - 1,
        life: 0,
        maxLife: 30 + Math.random() * 30,
        size: 2 * (0.5 + Math.random()),
        colour,
      });
    }
    loop.start();
  }

  function centre(config: { count: number; colour: string; spread: number }) {
    burst(window.innerWidth / 2, window.innerHeight / 2, config);
  }

  export function confirmBurst() {
    centre({ count: 30, colour: tokenRgb("--success", "79, 214, 156"), spread: 6 });
  }

  export function errorBurst() {
    centre({ count: 15, colour: tokenRgb("--danger", "244, 124, 124"), spread: 3 });
  }

  export function gestureBurst(_gesture: string) {
    centre({ count: 25, colour: tokenRgb("--accent"), spread: 5 });
  }

  // Hidden mid-burst: drop it and leave a clear canvas.
  $effect(() => {
    if ($pageVisible && !$reducedMotion) return;
    loop.stop();
    particles = [];
    const ctx = canvasEl?.getContext("2d");
    if (canvasEl && ctx) ctx.clearRect(0, 0, canvasEl.width, canvasEl.height);
  });

  onDestroy(() => loop.stop());
</script>

<canvas bind:this={canvasEl} class="particle-canvas" width="0" height="0"></canvas>

<style>
  .particle-canvas {
    position: fixed;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 9999;
  }
</style>
