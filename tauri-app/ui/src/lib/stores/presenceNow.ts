/** The presence state now, from the voice half (stores/presence.ts) and the session (running task, open approval). */
import { derived } from "svelte/store";
import { describePhase } from "../utils/phase";
import { presenceState, voicePresence, type PresenceState } from "./presence";
import { session } from "./session";

export const presence = derived([voicePresence, session], ([$voice, $session]): PresenceState =>
  presenceState({
    listening: $voice.listening,
    heard: $voice.heard,
    speaking: $voice.speaking,
    working: $session.loading,
    waitingOnYou:
      Boolean($session.confirmRequired) ||
      Boolean($session.question && !$session.loading) ||
      ($session.loading && describePhase($session.phase).waitingOnYou),
  }),
);
