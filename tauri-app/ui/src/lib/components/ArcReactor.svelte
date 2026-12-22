<script lang="ts">
  /**
   * ArcReactor: Heliox's mark in the titlebar. At rest it is one still frame and no frame loop runs. Its ring turns
   * while a task runs, and for a moment after a result Heliox checked it sends out a short burst; then it settles and
   * stops. While Heliox waits on you it is drawn in amber and stays still. Nothing runs while the window is hidden,
   * and with reduced motion only its colour changes.
   */
  import { onDestroy, onMount } from "svelte";
  import { session } from "../stores/session";
  import { presence } from "../stores/presenceNow";
  import { FrameLoop, pageVisible, reducedMotion, tokenRgb } from "../utils/motion";

  let canvasEl: HTMLCanvasElement | undefined = $state();
  let rotation = 0;
  let particles: Particle[] = [];
  let glow = 0.4;
  let colour = "95, 214, 234";
  /** Until this time (performance.now) the mark stays bright after a verified result. */
  let brightUntil = 0;
  const mountedClock = Date.now();

  interface Particle {
    x: number;
    y: number;
    vx: number;
    vy: number;
    life: number;
    maxLife: number;
    size: number;
  }

  let waiting = $derived($presence === "waiting");
  // A task paused on the person's answer does not turn: nothing moves against a decision.
  let spinning = $derived($session.loading && !waiting);
  let mayMove = $derived($pageVisible && !$reducedMotion);

  function spawnParticles(count: number) {
    for (let i = 0; i < count; i++) {
      const angle = (Math.PI * 2 * i) / count + Math.random() * 0.5;
      const speed = 1 + Math.random() * 2;
      particles.push({
        x: 20,
        y: 20,
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed,
        life: 1,
        maxLife: 30 + Math.random() * 20,
        size: 1 + Math.random() * 2,
      });
    }
  }

  function draw() {
    const ctx = canvasEl?.getContext("2d");
    if (!canvasEl || !ctx) return;
    const w = canvasEl.width;
    const h = canvasEl.height;
    const cx = w / 2;
    const cy = h / 2;
    ctx.clearRect(0, 0, w, h);

    const outer = ctx.createRadialGradient(cx, cy, 4, cx, cy, 18);
    outer.addColorStop(0, `rgba(${colour}, ${0.15 + glow * 0.3})`);
    outer.addColorStop(0.6, `rgba(${colour}, ${0.03 + glow * 0.08})`);
    outer.addColorStop(1, `rgba(${colour}, 0)`);
    ctx.fillStyle = outer;
    ctx.fillRect(0, 0, w, h);

    ctx.strokeStyle = `rgba(${colour}, ${0.3 + glow * 0.4})`;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(cx, cy, 14, 0, Math.PI * 2);
    ctx.stroke();

    const segments = 8;
    ctx.strokeStyle = `rgba(${colour}, ${0.4 + glow * 0.4})`;
    ctx.lineWidth = 2;
    for (let i = 0; i < segments; i++) {
      const start = rotation + (Math.PI * 2 * i) / segments;
      ctx.beginPath();
      ctx.arc(cx, cy, 11, start, start + (Math.PI * 2) / (segments * 1.8));
      ctx.stroke();
    }

    ctx.strokeStyle = `rgba(${colour}, ${0.5 + glow * 0.3})`;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, 7, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = `rgba(${colour}, ${0.3 + glow * 0.3})`;
    for (let i = 0; i < 3; i++) {
      const angle = -rotation * 1.5 + (Math.PI * 2 * i) / 3;
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(angle) * 3, cy + Math.sin(angle) * 3);
      ctx.lineTo(cx + Math.cos(angle) * 7, cy + Math.sin(angle) * 7);
      ctx.stroke();
    }

    const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, 4);
    core.addColorStop(0, `rgba(${colour}, ${0.85 + glow * 0.15})`);
    core.addColorStop(0.6, `rgba(${colour}, ${0.5 + glow * 0.3})`);
    core.addColorStop(1, `rgba(${colour}, 0)`);
    ctx.fillStyle = core;
    ctx.beginPath();
    ctx.arc(cx, cy, 4, 0, Math.PI * 2);
    ctx.fill();

    for (const p of particles) {
      const alpha = 1 - p.life / p.maxLife;
      ctx.fillStyle = `rgba(${colour}, ${alpha * 0.8})`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.size * alpha, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  const loop = new FrameLoop((dt) => {
    const now = performance.now();
    const bright = now < brightUntil;
    const targetGlow = spinning || bright ? 1 : 0.4;
    glow += (targetGlow - glow) * (1 - Math.exp(-dt / 200));
    if (spinning) rotation += 0.04 * (dt / 16);
    particles = particles.filter((p) => {
      p.x += p.vx;
      p.y += p.vy;
      p.vx *= 0.97;
      p.vy *= 0.97;
      p.life++;
      return p.life < p.maxLife;
    });
    draw();
    const done = !spinning && !bright && !particles.length && Math.abs(glow - 0.4) < 0.01;
    if (done) {
      glow = 0.4;
      draw();
    }
    return !done && mayMove;
  });

  // Turning while a task runs; the loop settles and stops by itself after it ends.
  $effect(() => {
    if (spinning && mayMove) loop.start();
  });

  // Hidden or reduced motion: stop at once and leave a still frame.
  $effect(() => {
    if (!mayMove) {
      loop.stop();
      particles = [];
      glow = 0.4;
      draw();
    }
  });

  // The colour follows the theme and the state: amber while Heliox waits on you, the accent otherwise.
  $effect(() => {
    const token = waiting ? "--warning" : "--accent";
    colour = tokenRgb(token, waiting ? "242, 193, 78" : "95, 214, 234");
    if (!loop.running) draw();
  });

  // A result Heliox checked and found right, arriving now (not one restored from history): a short burst.
  let seen = 0;
  $effect(() => {
    const msgs = $session.messages;
    if (msgs.length > seen) {
      const last = msgs[msgs.length - 1];
      if (last?.type === "result" && last.verification?.passed && last.timestamp >= mountedClock && mayMove) {
        spawnParticles(16);
        brightUntil = performance.now() + 800;
        loop.start();
      }
    }
    seen = msgs.length;
  });

  let themeObserver: MutationObserver | null = null;
  onMount(() => {
    draw();
    if (typeof MutationObserver !== "undefined") {
      themeObserver = new MutationObserver(() => {
        colour = tokenRgb(waiting ? "--warning" : "--accent");
        if (!loop.running) draw();
      });
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    }
  });

  onDestroy(() => {
    loop.stop();
    themeObserver?.disconnect();
  });
</script>

<div class="arc-reactor-wrap">
  <canvas bind:this={canvasEl} class="arc-reactor" width="40" height="40"></canvas>
</div>

<style>
  .arc-reactor-wrap {
    width: 28px;
    height: 28px;
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .arc-reactor {
    width: 28px;
    height: 28px;
  }
</style>
