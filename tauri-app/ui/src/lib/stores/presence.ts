/**
 * Heliox's presence: whether it is listening, has just heard you, is working, is speaking or is waiting on you. The
 * voice half is written by VoiceControl (and the microphone level by AudioVisualizer); the task half comes from the
 * session. One function turns both into the single state the composer's presence line, the chat background and the
 * titlebar mark show, so all three always agree.
 */
import { writable } from "svelte/store";

export interface VoicePresence {
  /** Heliox is taking in speech meant for it right now (push to talk, or after the wake phrase). */
  listening: boolean;
  /** The microphone level while listening, 0 to 1, smoothed. 0 when not listening. */
  level: number;
  /** The final words were just handed over; true for HEARD_MS. */
  heard: boolean;
  /** Heliox's voice is playing. */
  speaking: boolean;
}

export type PresenceState = "idle" | "listening" | "heard" | "working" | "speaking" | "waiting";

/** How long "heard" holds before the working line takes over: about when the daemon's hum is heard. */
export const HEARD_MS = 600;

const initial: VoicePresence = { listening: false, level: 0, heard: false, speaking: false };

function createVoicePresence() {
  const { subscribe, set, update } = writable<VoicePresence>(initial);
  let heardTimer: ReturnType<typeof setTimeout> | null = null;

  return {
    subscribe,
    setListening(listening: boolean) {
      update((s) => (s.listening === listening ? s : { ...s, listening, level: listening ? s.level : 0 }));
    },
    setLevel(level: number) {
      const clamped = Math.max(0, Math.min(1, Number.isFinite(level) ? level : 0));
      update((s) => (s.listening && s.level !== clamped ? { ...s, level: clamped } : s));
    },
    setSpeaking(speaking: boolean) {
      update((s) => (s.speaking === speaking ? s : { ...s, speaking }));
    },
    /** The final transcript went to Heliox: the line contracts to its centre, then working takes over. */
    markHeard() {
      if (heardTimer) clearTimeout(heardTimer);
      update((s) => ({ ...s, listening: false, level: 0, heard: true }));
      heardTimer = setTimeout(() => {
        heardTimer = null;
        update((s) => ({ ...s, heard: false }));
      }, HEARD_MS);
    },
    reset() {
      if (heardTimer) clearTimeout(heardTimer);
      heardTimer = null;
      set(initial);
    },
  };
}

export const voicePresence = createVoicePresence();

export interface PresenceInputs {
  listening: boolean;
  heard: boolean;
  speaking: boolean;
  /** A task is running. */
  working: boolean;
  /** An approval or a question is open: Heliox is paused until the person answers. */
  waitingOnYou: boolean;
}

/** One state, in priority order: waiting on you, speaking, heard, working, listening, idle. */
export function presenceState(inputs: PresenceInputs): PresenceState {
  if (inputs.waitingOnYou) return "waiting";
  if (inputs.speaking) return "speaking";
  if (inputs.heard) return "heard";
  if (inputs.working) return "working";
  if (inputs.listening) return "listening";
  return "idle";
}

/** Whether a state is one where Heliox is attending or acting (the accent colour, and motion where allowed). */
export function isActive(state: PresenceState): boolean {
  return state === "listening" || state === "heard" || state === "working" || state === "speaking";
}
