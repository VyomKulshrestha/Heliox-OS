/**
 * When the window may move. At rest nothing animates: a canvas draws one still frame and no frame loop runs. A loop
 * runs only while the state it stands for lasts, and never while the window is hidden or minimised or the person
 * asked their system for reduced motion.
 */
import { readable } from "svelte/store";

const REDUCE_QUERY = "(prefers-reduced-motion: reduce)";

function mediaQuery(query: string): MediaQueryList | null {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return null;
  try {
    return window.matchMedia(query);
  } catch {
    return null;
  }
}

/** True when the system asks for reduced motion. */
export function prefersReducedMotion(): boolean {
  return Boolean(mediaQuery(REDUCE_QUERY)?.matches);
}

export const reducedMotion = readable(prefersReducedMotion(), (set) => {
  const query = mediaQuery(REDUCE_QUERY);
  if (!query?.addEventListener) return;
  const onChange = (event: MediaQueryListEvent) => set(event.matches);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
});

function isVisible(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

/** False while the window is hidden or minimised. */
export const pageVisible = readable(isVisible(), (set) => {
  if (typeof document === "undefined") return;
  const onChange = () => set(isVisible());
  document.addEventListener("visibilitychange", onChange);
  return () => document.removeEventListener("visibilitychange", onChange);
});

/**
 * A requestAnimationFrame loop that runs only between start() and stop(), or until its step returns false. The step
 * gets the time since the previous frame in milliseconds (capped, so a frame after a stall does not jump).
 */
export class FrameLoop {
  private id = 0;
  private last = 0;
  private readonly step: (dtMs: number) => boolean;

  constructor(step: (dtMs: number) => boolean) {
    this.step = step;
  }

  get running(): boolean {
    return this.id !== 0;
  }

  start(): void {
    if (this.id !== 0 || typeof requestAnimationFrame !== "function") return;
    this.last = 0;
    this.id = requestAnimationFrame(this.tick);
  }

  stop(): void {
    if (this.id !== 0 && typeof cancelAnimationFrame === "function") cancelAnimationFrame(this.id);
    this.id = 0;
  }

  private tick = (now: number) => {
    const dt = this.last ? Math.min(64, now - this.last) : 16;
    this.last = now;
    // Cleared before the step, so a step that calls stop() is not undone by the request below.
    this.id = -1;
    const more = this.step(dt);
    if (this.id !== -1) return; // stop() was called from inside the step
    this.id = more ? requestAnimationFrame(this.tick) : 0;
  };
}

/** A colour token of the current theme as "r, g, b", for canvas drawing that follows the theme. */
export function tokenRgb(name: string, fallback = "95, 214, 234"): string {
  if (typeof document === "undefined" || typeof getComputedStyle !== "function") return fallback;
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value)?.[1];
  if (!hex) return fallback;
  const full =
    hex.length === 3
      ? hex
          .split("")
          .map((c) => c + c)
          .join("")
      : hex;
  const n = Number.parseInt(full, 16);
  return `${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}`;
}
