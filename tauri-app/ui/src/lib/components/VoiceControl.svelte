<script lang="ts">
  /**
   * VoiceControl — JARVIS-like voice input using Web Speech API.
   * Push-to-talk or continuous listening with wake word "Hey Heliox".
   *
   * Features:
   *  - Real-time speech-to-text transcription
   *  - Visual pulse animation while listening
   *  - Auto-submit transcribed text as command
   *  - Text-to-speech for responses
   */

  import { session } from "../stores/session";
  import { companion } from "../stores/companion";
  import { multimodal } from "../stores/multimodal";
  import RecogniserStopped, { stoppedRecogniser, type StoppedRecogniser } from "./RecogniserStopped.svelte";
  import AudioVisualizer from "./AudioVisualizer.svelte";
  import { call, offNotification, onNotification } from "../api/daemon";
  import { onDestroy, onMount } from "svelte";
  import { get } from "svelte/store";
  import { settings } from "../stores/settings";
  import { daemonStarting, LISTENING_STARTS_LINE } from "../stores/startup";
  import { voicePresence } from "../stores/presence";

  /** The conversation is empty: the words being heard are the centre of the window, so they show large. */
  let { stage = false }: { stage?: boolean } = $props();

  // ── State ──
  let isListening = $state(false);
  let isSpeaking = $state(false);
  let transcript = $state("");
  let interimTranscript = $state("");
  let wakeWordActive = $state(false);
  let pulseIntensity = $state(0);
  let error = $state("");
  let pushToTalkEnabled = $state(true);
  let wakeWordBusy = $state(false);
  // Before ready the daemon holds voice_listener_start, so nothing hears speech yet; always-listening running means
  // it is ready. Push to talk waits too (stores/startup.ts).
  let waitingForHeliox = $derived($daemonStarting && !wakeWordActive);
  const continuousPreferenceKey = "heliox-continuous-listening-enabled";
  let listenerHealthTimer: ReturnType<typeof setInterval> | null = null;
  let listenerRetryAfter = 0;
  let listenerStartFailures = 0;
  // Always listening: between the wake phrase (or a reply window's first words) and the final words, Heliox is
  // taking in speech meant for it. The rest of the time always-listening is at rest, and nothing moves for it.
  let attentive = $state(false);
  let attentiveTimer: ReturnType<typeof setTimeout> | null = null;
  /** With no word for this long, attention ends even if no final words came. */
  const ATTENTIVE_MS = 8000;
  function setAttentive(on: boolean) {
    if (attentiveTimer) clearTimeout(attentiveTimer);
    attentiveTimer = on ? setTimeout(() => (attentive = false), ATTENTIVE_MS) : null;
    attentive = on;
  }
  let hearingYou = $derived((isListening && !wakeWordActive) || attentive);
  $effect(() => voicePresence.setListening(hearingYou));
  $effect(() => voicePresence.setSpeaking(isSpeaking));

  function resetListenerRetry() {
    listenerRetryAfter = 0;
    listenerStartFailures = 0;
  }

  function deferListenerRetry() {
    listenerStartFailures += 1;
    const delayMs = Math.min(300_000, 15_000 * 2 ** Math.min(listenerStartFailures - 1, 5));
    listenerRetryAfter = Date.now() + delayMs;
  }

  // ── Speech Recognition ──
  let recognition: any = null;
  const SpeechRecognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;

  function initRecognition() {
    if (!SpeechRecognition) {
      error = "Speech recognition not supported in this browser. Use Chrome or Edge.";
      return null;
    }

    const rec = new SpeechRecognition();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = "en-US";
    rec.maxAlternatives = 1;
    rec.onspeechstart = () => {
      // Human speech always owns the audio channel. This stops narration or
      // a task response before the recognized phrase is routed as a live
      // correction, preventing Heliox from talking over the user.
      companion.humanSpeechStarted();
      isSpeaking = false;
    };

    rec.onresult = (event: any) => {
      let interim = "";
      let final = "";

      for (let i = event.resultIndex; i < event.results.length; i++) {
        const text = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          final += text;
        } else {
          interim += text;
        }
      }

      interimTranscript = interim;

      if (final) {
        companion.humanSpeechEnded();
        // Check for wake word in continuous mode
        if (wakeWordActive) {
          const lower = final.toLowerCase().trim();
          if (lower.includes("hey heliox") || lower.includes("hey heliox,") || lower.startsWith("heliox")) {
            // Extract command after wake word
            const command = lower
              .replace(/hey heliox[,]?\s*/i, "")
              .replace(/^heliox[,]?\s*/i, "")
              .trim();
            if (command) {
              transcript = command;
              submitVoiceCommand(command);
            }
          }
        } else {
          // Push-to-talk mode — submit everything
          transcript = final.trim();
          if (transcript) {
            submitVoiceCommand(transcript);
          }
        }
      }

      // Animate pulse based on interim text length
      pulseIntensity = Math.min(1, interim.length / 30);
    };

    rec.onerror = (event: any) => {
      if (event.error === "no-speech" || event.error === "aborted") {
        companion.humanSpeechEnded();
        return;
      }
      companion.humanSpeechEnded();
      console.error("Speech recognition error:", event.error);
      error = `Mic error: ${event.error}`;
      // Do not retry automatically after a permission error, but keep the
      // explicit push-to-talk action available. This lets the user grant
      // microphone access in OS/app settings and retry without reloading.
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        error = "Microphone access is blocked. Allow it in app or OS settings, then press Push to talk again.";
        recognition = null;
      }
      isListening = false;
    };

    rec.onend = () => {
      // Only restart if in wake word mode AND no error occurred AND voice is enabled
      isListening = false;
      pulseIntensity = 0;
      companion.humanSpeechEnded();
    };

    return rec;
  }

  function toggleListening() {
    if (wakeWordActive) {
      // Always-listening is on: the button means "my next sentence is for you", no wake phrase needed.
      void call("voice_listen_now").catch(() => {});
      pulseIntensity = 0.6;
      return;
    }
    if (isListening) {
      stopListening();
    } else {
      startListening(false);
    }
  }

  function startListening(continuous: boolean) {
    if (!recognition) {
      recognition = initRecognition();
    }
    if (!recognition) return;

    companion.humanSpeechStarted();
    isSpeaking = false;
    wakeWordActive = continuous;
    error = "";
    transcript = "";
    interimTranscript = "";

    try {
      recognition.start();
      isListening = true;
    } catch (e) {
      // Already started, restart
      recognition.stop();
      setTimeout(() => {
        try {
          recognition.start();
          isListening = true;
        } catch {
          /* ignore */
        }
      }, 100);
    }
  }

  function stopListening() {
    wakeWordActive = false;
    if (recognition) {
      recognition.stop();
    }
    isListening = false;
    pulseIntensity = 0;
    companion.humanSpeechEnded();
  }

  async function toggleWakeWord() {
    if (wakeWordBusy) return;
    wakeWordBusy = true;
    error = "";
    try {
      if (wakeWordActive) {
        const result = await call<{ status: string }>("voice_listener_stop");
        if (result.status !== "stopped" && result.status !== "not_running") {
          throw new Error("Daemon rejected wake-word stop");
        }
        wakeWordActive = false;
        isListening = false;
        localStorage.setItem(continuousPreferenceKey, "false");
      } else {
        resetListenerRetry();
        const result = await call<{ status: string; message?: string }>("voice_listener_start", {
          wake_words: ["hey heliox", "heliox", "hey pilot"],
        });
        if (result.status !== "started" && result.status !== "already_running") {
          throw new Error(result.message || "Daemon rejected wake-word start");
        }
        wakeWordActive = true;
        isListening = true;
        resetListenerRetry();
        localStorage.setItem(continuousPreferenceKey, "true");
      }
    } catch (err) {
      error = err instanceof Error ? err.message : "Wake-word listener unavailable";
    } finally {
      wakeWordBusy = false;
    }
  }

  // A live caption while the person talks (streaming engine), and "still listening" when they pause mid-thought.
  let holding = $state(false);
  // The local voice is loading (up to ~25 s from cold): say a spoken reply is coming instead of going silent.
  let preparingVoice = $state("");
  // The recognisers' first inference after start (hearing_loading .. hearing_ready): a sentence said now is heard once
  // they are warm, so the bar says so instead of looking deaf.
  let warmingEars = $state("");
  // The microphone fault on the bar now ("" when none): it is cleared only by microphone_recovered.
  let micFault = $state("");
  // Speech recognition stopped and stays stopped until the person chooses Try again.
  let recogniserStopped = $state<StoppedRecogniser | null>(null);

  /** The daemon's one readiness answer (health's ready.hears), read on connecting: a window opened after the
   * listener started shows what the events before it said. */
  async function readHearing() {
    try {
      const health = (await call("health")) as {
        ready?: { hears?: { state?: string; reason?: string; recogniser?: unknown } };
      };
      const hears = health?.ready?.hears;
      if (!hears) return;
      recogniserStopped = hears.recogniser ? stoppedRecogniser(hears.recogniser) : null;
      if (recogniserStopped) {
        warmingEars = "";
        return;
      }
      if (hears.state === "loading" && !micFault) warmingEars = hears.reason || "Getting ready to listen…";
      else if (hears.state === "fault" && hears.reason) {
        if (micFault !== hears.reason) showDeviceNotice(hears.reason);
        micFault = hears.reason;
        warmingEars = "";
      } else if (hears.state === "on" || hears.state === "off") {
        // Heard, or not listening at all: nothing is loading. A missed hearing_ready never leaves the bar waiting.
        warmingEars = "";
        if (hears.state === "on" && micFault) {
          micFault = "";
          showDeviceNotice("");
        }
      }
    } catch {
      // An older daemon, or not connected yet: the events still say it.
    }
  }
  let inCall = $state("");
  // The microphone or speakers failed or changed: what Heliox is doing about it (cleared when sound flows again).
  let deviceNotice = $state("");
  let deviceTimer: ReturnType<typeof setTimeout> | null = null;
  // A headset in Bluetooth call mode: listen with another microphone instead, if the person presses the button.
  let inputOffer = $state<{ headset: string; id: string; name: string } | null>(null);
  // No speech model on this computer: the voice bar offers the set recommended for the language setting, with its
  // size. Nothing downloads until the person presses the button and then confirms; the full list is in Settings.
  let modelsNeeded = $state(false);
  let modelOffer = $state<{ ids: string[]; bytes: number; left: number; where: string } | null>(null);
  let confirmingDownload = $state(false);
  // The offer's download under way: progress per model, and Stop (the partial is kept; the offer then continues it).
  let offerProgress = $state<Record<string, { received: number; total: number; state: string }>>({});
  let offerRunning = $state(false);
  function openSpeechModels() {
    window.dispatchEvent(new CustomEvent("heliox:open-settings", { detail: { section: "voice-models" } }));
  }
  function offerSize(bytes: number): string {
    return `${Math.max(1, Math.round(bytes / 1_048_576))} MB`;
  }
  // After a stop, a failure or no answer: the offer again, for what is left (the daemon keeps the partial file).
  function offerAgain(message: string) {
    offerRunning = false;
    const offer = modelOffer;
    if (offer) {
      const done = Object.values(offerProgress).reduce((sum, p) => sum + (p.received || 0), 0);
      modelOffer = { ...offer, left: Math.max(0, offer.bytes - done) };
    }
    if (message) showDeviceNotice(message, 8000);
  }
  async function downloadOffer() {
    const offer = modelOffer;
    confirmingDownload = false;
    if (!offer) return;
    offerRunning = true;
    try {
      for (const id of offer.ids) {
        // The daemon fetches them one at a time; a second one waits its turn.
        const result = await call<{ status?: string; message?: string }>("speech_model_download", { id });
        if (result?.status === "error") {
          offerAgain(result.message || "The download could not start.");
          return;
        }
      }
    } catch {
      offerAgain("Heliox did not answer, so the download did not start. Try again in a moment.");
    }
  }
  async function stopOffer() {
    const offer = modelOffer;
    if (!offer) return;
    try {
      for (const id of offer.ids) await call("speech_model_cancel", { id }); // the active one stops, waiting ones drop
      offerAgain("");
    } catch {
      offerAgain("Heliox did not answer; the download may still be running. Settings, Voice shows it.");
    }
  }
  const offerHandler = (method: string, params: unknown) => {
    if (method !== "speech_model_progress" || !modelOffer) return;
    const update = params as { id: string; received: number; total: number; state: string; message?: string };
    if (!modelOffer.ids.includes(update.id)) return;
    offerProgress = { ...offerProgress, [update.id]: update };
    const states = modelOffer.ids.map((id) => offerProgress[id]?.state);
    if (states.every((state) => state === "ready")) {
      offerRunning = false;
      modelsNeeded = false;
      showDeviceNotice("Speech models ready.", 6000);
    } else if (update.state === "failed") {
      offerAgain(update.message || "The download stopped.");
    } else if (update.state === "cancelled") {
      // Stopped here or in Settings, Voice: the offer comes back for what is left.
      offerAgain(offerRunning ? "Download stopped. It continues from here next time." : "");
    }
  };
  function offerPercent(): number {
    const offer = modelOffer;
    if (!offer || !offer.bytes) return 0;
    const received = Object.values(offerProgress).reduce((sum, p) => sum + (p.received || 0), 0);
    return Math.min(100, Math.round((100 * received) / offer.bytes));
  }
  async function acceptInputOffer() {
    const offer = inputOffer;
    if (!offer) return;
    inputOffer = null;
    const choices = { ...(get(settings).voice?.headset_input_choices ?? {}), [offer.headset]: offer.id };
    const saved = await settings.updateSectionDetailed("voice", { headset_input_choices: choices });
    showDeviceNotice(
      saved.ok
        ? `Listening with ${offer.name} while ${offer.headset} is connected. Undo in Settings, Voice.`
        : `Not changed: ${saved.message}`,
      8000,
    );
  }
  function showDeviceNotice(text: string, clearAfterMs = 0) {
    deviceNotice = text;
    if (deviceTimer) clearTimeout(deviceTimer);
    deviceTimer = clearAfterMs ? setTimeout(() => (deviceNotice = ""), clearAfterMs) : null;
  }
  let preparingTimer: ReturnType<typeof setTimeout> | null = null;
  let replyTimer: ReturnType<typeof setTimeout> | null = null;
  let captionTimer: ReturnType<typeof setTimeout> | null = null;
  function showCaption(text: string) {
    interimTranscript = text;
    if (captionTimer) clearTimeout(captionTimer);
    captionTimer = setTimeout(() => {
      interimTranscript = "";
      holding = false;
    }, 4000);
  }

  const voiceStatusHandler = (method: string, params: unknown) => {
    const payload = (params ?? {}) as Record<string, unknown>;
    if (method === "voice_partial") {
      holding = false;
      showCaption(String(payload.text ?? ""));
      if (wakeWordActive) setAttentive(true);
      return;
    }
    if (method === "voice_command") {
      holding = false;
      interimTranscript = "";
      setAttentive(false);
      voicePresence.markHeard();
      return;
    }
    if (method !== "voice_status") return;
    const status = String(payload.status ?? "");
    if (status === "voice_loading") {
      preparingVoice = String(payload.message ?? "") || "Getting my voice ready…";
      if (preparingTimer) clearTimeout(preparingTimer);
      if (deviceTimer) clearTimeout(deviceTimer);
      preparingTimer = setTimeout(() => (preparingVoice = ""), 90000);
      return;
    }
    if (status === "recogniser_stopped") {
      recogniserStopped = stoppedRecogniser(payload);
      warmingEars = "";
      return;
    }
    if (status === "hearing_loading") {
      recogniserStopped = null;
      // A microphone fault already on the bar says why nothing is heard; "getting ready" would contradict it.
      if (!micFault) warmingEars = String(payload.message ?? "") || "Getting ready to listen…";
      return;
    }
    if (status === "hearing_ready") {
      recogniserStopped = null;
      warmingEars = "";
      return;
    }
    if (status === "voice_put_aside") {
      // A chosen voice that is not on the computer or made no sound in its test: the voice that worked goes on, and
      // the bar says so once.
      showDeviceNotice(String(payload.message ?? ""), 12000);
      return;
    }
    if (status === "hearing_not_ready") {
      // A sentence came before Heliox could hear: it was not taken, and the person is asked to say it again. Not
      // while the microphone has a fault: the fault message stays, since saying it again would not help.
      if (!micFault) showDeviceNotice(String(payload.message ?? ""), 8000);
      return;
    }
    if (status === "in_call") {
      inCall = String(payload.message ?? "") || "Quiet while you're in a call";
      return;
    }
    if (status === "call_ended") {
      inCall = "";
      return;
    }
    if (status === "microphone_problem") {
      // The fault wins over "Getting ready to listen…": loading never ends on the bar while the microphone is down.
      micFault = String(payload.message ?? "") || "The microphone stopped; reopening it.";
      warmingEars = "";
      showDeviceNotice(micFault);
      return;
    }
    if (status === "recogniser_out_of_memory") {
      // A recogniser ran out of memory: what Heliox listens with now, or that it cannot hear, until it is freed.
      showDeviceNotice(String(payload.message ?? ""));
      return;
    }
    if (status === "recogniser_missing") {
      showDeviceNotice(String(payload.message ?? "") || "Speech recognition needs a model.");
      const offer = payload.recommended as
        { missing?: string[]; missing_bytes?: number; partial_bytes?: number; where?: string } | null | undefined;
      const bytes = Number(offer?.missing_bytes ?? 0);
      modelOffer = offer?.missing?.length
        ? {
            ids: offer.missing,
            bytes,
            left: Math.max(0, bytes - Number(offer.partial_bytes ?? 0)),
            where: String(offer.where ?? ""),
          }
        : null;
      modelsNeeded = true;
      return;
    }
    if (status === "microphone_quality") {
      showDeviceNotice(String(payload.message ?? ""));
      const suggested = payload.suggested_input as { id?: string; name?: string } | null | undefined;
      inputOffer =
        payload.reason === "narrowband" && suggested?.id && suggested.name && payload.headset
          ? { headset: String(payload.headset), id: String(suggested.id), name: String(suggested.name) }
          : null;
      return;
    }
    if (status === "voice_output_failed") {
      // Heliox's voice did not work: the reply is shown as a caption, long enough to read, and what to check once
      // (the message is empty after the first time).
      const said = String(payload.text ?? "");
      interimTranscript = said;
      if (captionTimer) clearTimeout(captionTimer);
      captionTimer = setTimeout(
        () => {
          interimTranscript = "";
        },
        Math.max(6000, said.split(/\s+/).length * 450),
      );
      if (payload.message) showDeviceNotice(String(payload.message));
      return;
    }
    if (status === "not_addressed") {
      // Someone clearly spoke to Heliox without the wake phrase. Sent once per session (pilot.system.addressing).
      showDeviceNotice(String(payload.message ?? ""), 6000);
      return;
    }
    if (status === "microphone_recovered") micFault = "";
    if (status === "microphone_recovered" || status === "speaker_changed" || status === "voice_on_cpu") {
      showDeviceNotice(String(payload.message ?? ""), 6000);
      return;
    }
    if (status === "voice_ready" || status === "voice_unavailable") {
      preparingVoice = "";
      // Why the system voice speaks instead of Heliox's own (little memory, a failed load), said once by the daemon.
      if (status === "voice_unavailable" && payload.message) showDeviceNotice(String(payload.message), 10000);
      return;
    }
    if (status === "holding") {
      holding = true;
      if (wakeWordActive) setAttentive(true);
      showCaption(interimTranscript);
      pulseIntensity = 0.5;
      return;
    }
    if (status === "wake_detected" || status === "follow_up_detected") {
      companion.humanSpeechStarted();
      companion.humanSpeechEnded();
      transcript = String(payload.transcript ?? "");
      pulseIntensity = 1;
      setAttentive(true);
    } else if (status === "follow_up_ready") {
      // A reply without the wake phrase is taken for these few seconds; then the bar goes back to plain listening.
      pulseIntensity = 0.6;
      if (replyTimer) clearTimeout(replyTimer);
      const seconds = Number(payload.seconds ?? 0);
      replyTimer =
        seconds > 0
          ? setTimeout(() => {
              if (pulseIntensity === 0.6) pulseIntensity = 0.4;
            }, seconds * 1000)
          : null;
    } else if (status === "timeout") {
      companion.humanSpeechEnded();
      error = String(payload.message ?? "Voice command timed out.");
      pulseIntensity = 0;
      setAttentive(false);
    } else if (status === "listening") {
      pulseIntensity = 0.4;
    }
  };

  const handleVoiceCommandRequest = (event: Event) => {
    const respond = (event as CustomEvent<{ respond?: (message: string) => void }>).detail?.respond;
    // The dashboard must reuse this component's recognizer. Starting another
    // Web Speech instance would contend with continuous listening and can
    // deliver the same phrase twice. When the daemon listener is active, it
    // already owns the microphone and the user can speak the wake phrase.
    if (wakeWordActive) {
      error = "";
      pulseIntensity = 0.6;
      respond?.("Always listening is active - say 'Hey Heliox' followed by your command");
      return;
    }
    if (!SpeechRecognition) {
      respond?.("Speech recognition is unavailable in this runtime");
      return;
    }
    startListening(false);
    respond?.("Listening for your Heliox command...");
  };

  onNotification(voiceStatusHandler);
  onNotification(offerHandler);
  onDestroy(() => {
    if (captionTimer) clearTimeout(captionTimer);
    if (preparingTimer) clearTimeout(preparingTimer);
    if (replyTimer) clearTimeout(replyTimer);
    if (deviceTimer) clearTimeout(deviceTimer);
    if (attentiveTimer) clearTimeout(attentiveTimer);
    voicePresence.setListening(false);
    voicePresence.setSpeaking(false);
    offNotification(voiceStatusHandler);
    offNotification(offerHandler);
    window.removeEventListener("heliox:voice-command-request", handleVoiceCommandRequest);
    if (listenerHealthTimer) clearInterval(listenerHealthTimer);
  });

  async function ensureContinuousListener() {
    const preferred = localStorage.getItem(continuousPreferenceKey) !== "false";
    if (!preferred || wakeWordBusy || Date.now() < listenerRetryAfter) return;
    try {
      const stats = await call<{ running: boolean }>("voice_listener_stats");
      if (!stats.running) {
        const result = await call<{ status: string; message?: string }>("voice_listener_start", {
          wake_words: ["hey heliox", "heliox", "hey pilot"],
        });
        if (result.status !== "started" && result.status !== "already_running") {
          throw new Error(result.message || "Daemon rejected continuous listening");
        }
      }
      wakeWordActive = true;
      isListening = true;
      error = "";
      resetListenerRetry();
    } catch (err) {
      deferListenerRetry();
      error = err instanceof Error ? err.message : "Continuous voice listener unavailable";
    }
  }

  onMount(() => {
    window.addEventListener("heliox:voice-command-request", handleVoiceCommandRequest);
    void ensureContinuousListener();
    void readHearing();
    // Re-arm after a daemon restart or transient disconnect. The persisted
    // preference remains false when the user explicitly turns listening off. The daemon's readiness is read with it,
    // so the bar never stays on "Getting ready to listen…" after the listener stopped or warmed unseen.
    listenerHealthTimer = setInterval(() => {
      void ensureContinuousListener();
      void readHearing();
    }, 5_000);
  });

  async function submitVoiceCommand(text: string) {
    // Stop listening temporarily in push-to-talk mode
    if (!wakeWordActive) {
      stopListening();
    }

    const wasTaskRunning = get(session).loading;
    // The words arrived: the presence line draws in to its centre now, before the daemon's spoken hum.
    voicePresence.markHeard();

    // Feed the same finalized transcript into the bounded fusion window
    // before execution. Fusion observes context/cancellation only; the
    // session command remains the sole action-producing path.
    multimodal.onVoiceInput(text, 0.9, true);
    try {
      await call("voice_event", { transcript: text, confidence: 0.9, is_final: true });
    } catch (cause) {
      console.warn("Voice fusion context unavailable; command routing continues safely.", cause);
    }

    // The session store routes speech to the same out-of-band correction
    // channel as typed input whenever a task is active.
    await session.sendCommand(text);

    // The original voice command already owns the one final-response
    // subscription. A spoken correction gets an immediate companion
    // acknowledgment from the narration channel but must not install a
    // second subscriber, or the final result would be spoken twice.
    if (wasTaskRunning) {
      transcript = "";
      interimTranscript = "";
      return;
    }

    // Speak the response if voice is enabled
    // Wait for the response, then use the configured daemon TTS engine.
    const unsub = session.subscribe((s: any) => {
      if (!s.loading && s.messages.length > 0) {
        const lastMsg = s.messages[s.messages.length - 1];
        // The daemon's sentence for the ear when it sent one: the shown text can name a path or quote an error.
        if (lastMsg.type === "result" || lastMsg.type === "system") {
          speakText(lastMsg.spoken || lastMsg.text || "Done.", "final_answer");
          unsub();
        } else if (lastMsg.type === "error") {
          speakText(lastMsg.spoken || "Error: " + (lastMsg.text || "Something went wrong."), "task_failure");
          unsub();
        }
      }
    });

    transcript = "";
    interimTranscript = "";
  }

  // ── Text-to-Speech ──
  function speakText(text: string, channel: "final_answer" | "task_failure") {
    companion.speak({
      channel,
      text,
      onStart: () => {
        isSpeaking = true;
      },
      onEnd: () => {
        isSpeaking = false;
      },
      onError: () => {
        isSpeaking = false;
      },
    });
  }

  function stopSpeaking() {
    companion.stopAll();
    isSpeaking = false;
  }

  // Check support on mount
  $effect(() => {
    if (!SpeechRecognition) {
      pushToTalkEnabled = false;
    }
    // Preload voices
    window.speechSynthesis?.getVoices();

    call<{ running: boolean }>("voice_listener_stats")
      .then((stats) => {
        wakeWordActive = Boolean(stats.running);
        if (stats.running) isListening = true;
      })
      .catch(() => {});
  });
</script>

<div class="voice-control">
  <!-- Push-to-Talk Button -->
  <button
    class="voice-btn"
    class:listening={isListening && !wakeWordActive}
    class:hearing={hearingYou}
    class:disabled={waitingForHeliox || (!pushToTalkEnabled && !wakeWordActive)}
    onclick={toggleListening}
    disabled={waitingForHeliox || (!pushToTalkEnabled && !wakeWordActive)}
    title={waitingForHeliox
      ? LISTENING_STARTS_LINE
      : wakeWordActive
        ? "Talk to Heliox now"
        : isListening
          ? "Stop listening"
          : "Push to talk"}
    aria-label={waitingForHeliox
      ? LISTENING_STARTS_LINE
      : wakeWordActive
        ? "Talk to Heliox now"
        : isListening
          ? "Stop listening"
          : "Push to talk"}
  >
    <div class="pulse-ring" style="--intensity: {pulseIntensity}"></div>
    <svg class="mic-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      {#if isListening && !wakeWordActive}
        <rect x="9" y="2" width="6" height="12" rx="3" fill="currentColor" />
        <path d="M5 10a7 7 0 0 0 14 0" />
        <line x1="12" y1="17" x2="12" y2="21" />
      {:else}
        <rect x="9" y="2" width="6" height="12" rx="3" />
        <path d="M5 10a7 7 0 0 0 14 0" />
        <line x1="12" y1="17" x2="12" y2="21" />
        <line x1="8" y1="21" x2="16" y2="21" />
      {/if}
    </svg>
  </button>

  <!-- Said before ready is not heard: the microphone opens once Heliox is ready (stores/startup.ts). -->
  {#if waitingForHeliox}<span class="voice-starting" role="status">{LISTENING_STARTS_LINE}</span>{/if}

  <!-- Audio Visualizer -->
  <!-- The microphone level for the composer's presence line; it draws nothing itself. -->
  <AudioVisualizer active={hearingYou} />

  <!-- Wake Word Toggle -->
  <button
    class="wake-btn"
    class:active={wakeWordActive}
    class:disabled={wakeWordBusy}
    onclick={toggleWakeWord}
    disabled={wakeWordBusy}
    title={wakeWordActive ? "Disable continuous listening" : "Enable continuous listening"}
    aria-label={wakeWordActive ? "Disable continuous listening" : "Enable continuous listening"}
    aria-pressed={wakeWordActive}
  >
    <svg class="wave-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
      <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2z" />
      <path d="M8 12a4 4 0 0 0 8 0" />
      <circle cx="12" cy="10" r="1.5" fill="currentColor" />
    </svg>
    <span class="wake-label">{wakeWordActive ? "Always listening" : "Start listening"}</span>
  </button>

  <!-- Speaking Indicator -->
  {#if isSpeaking}
    <button class="speak-indicator" onclick={stopSpeaking} title="Click to stop speaking">
      <div class="speak-bars">
        <span class="bar"></span>
        <span class="bar"></span>
        <span class="bar"></span>
        <span class="bar"></span>
        <span class="bar"></span>
      </div>
    </button>
  {/if}

  <!-- Transcript Preview -->
  {#if interimTranscript || transcript || holding || preparingVoice || warmingEars || inCall || deviceNotice || recogniserStopped}
    <div class="transcript-preview" class:stage aria-live="polite">
      {#if stage && (transcript || interimTranscript)}
        <span class="said-state" data-testid="said-state">{transcript ? "Heard" : "Listening"}</span>
      {/if}
      {#if transcript}
        <span class="final">{transcript}</span>
      {/if}
      {#if interimTranscript}
        <span class="interim">{interimTranscript}</span>
      {/if}
      {#if holding}
        <span class="holding">Still listening…</span>
      {/if}
      {#if preparingVoice}
        <span class="holding">{preparingVoice}</span>
      {/if}
      {#if warmingEars}
        <span class="holding">{warmingEars}</span>
      {/if}
      {#if recogniserStopped}
        <RecogniserStopped stopped={recogniserStopped} />
      {/if}
      {#if inCall}
        <span class="holding">{inCall}</span>
      {/if}
      {#if deviceNotice}
        <span class="holding">{deviceNotice}</span>
      {/if}
      {#if modelsNeeded && modelOffer && offerRunning}
        <span class="holding" aria-live="polite">Downloading speech models… {offerPercent()}%</span>
        <button type="button" class="input-offer" onclick={stopOffer}>Stop</button>
      {:else if modelsNeeded && modelOffer && confirmingDownload}
        <button type="button" class="input-offer" onclick={downloadOffer}>
          Yes, download {offerSize(modelOffer.left)}
        </button>
        <button type="button" class="input-offer" onclick={() => (confirmingDownload = false)}>Not now</button>
        {#if modelOffer.where}<span class="holding">{modelOffer.where}</span>{/if}
      {:else if modelsNeeded && modelOffer}
        <button type="button" class="input-offer" onclick={() => (confirmingDownload = true)}>
          {modelOffer.left < modelOffer.bytes ? "Continue downloading" : "Download"} the recommended speech models ({offerSize(
            modelOffer.left,
          )})
        </button>
        <button type="button" class="input-offer" onclick={openSpeechModels}>Choose</button>
        {#if modelOffer.where}<span class="holding">{modelOffer.where}</span>{/if}
      {:else if modelsNeeded}
        <button type="button" class="input-offer" onclick={openSpeechModels}>Download a speech model</button>
      {/if}
      {#if inputOffer}
        <button type="button" class="input-offer" onclick={acceptInputOffer}>Use {inputOffer.name} for input</button>
      {/if}
    </div>
  {/if}

  {#if error}
    <div class="voice-error">{error}</div>
  {/if}
</div>

<style>
  .holding {
    margin-left: 6px;
    font-size: var(--text-xs);
    color: var(--accent);
  }
  @media (max-width: 880px) {
    .wake-label {
      display: none;
    }

    .wake-btn {
      width: 32px;
      padding: 0;
      justify-content: center;
    }
  }
  .voice-control {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 0 4px;
  }

  /* ── Push to Talk Button ── */
  .voice-btn {
    position: relative;
    width: 32px;
    height: 32px;
    border-radius: 50%;
    border: 1px solid var(--accent-line);
    background: var(--accent-muted);
    color: var(--accent);
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    transition:
      border-color var(--dur-fast) ease,
      background var(--dur-fast) ease;
    overflow: visible;
    flex-shrink: 0;
  }

  .voice-btn:hover {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 20%, transparent);
  }

  .voice-btn.listening {
    border-color: var(--danger);
    background: var(--danger-bg);
    color: var(--danger);
  }

  .voice-starting {
    color: var(--text-secondary);
    font-size: 11px;
    white-space: nowrap;
  }
  .voice-btn.disabled {
    opacity: 0.3;
    cursor: not-allowed;
  }

  .mic-icon {
    width: 18px;
    height: 18px;
    z-index: 1;
  }

  /* Pulse ring effect */
  .pulse-ring {
    position: absolute;
    inset: -4px;
    border-radius: 50%;
    border: 2px solid color-mix(in srgb, var(--accent) calc(var(--intensity, 0) * 60%), transparent);
    opacity: 0;
    pointer-events: none;
  }

  /* The ring pulses only while Heliox is taking in speech; always-listening at rest keeps it still. */
  .voice-btn.hearing .pulse-ring {
    animation: pulse-expand 1s ease-out infinite;
  }

  .voice-btn.listening .pulse-ring {
    border-color: color-mix(in srgb, var(--danger) calc(var(--intensity, 0) * 80%), transparent);
  }

  @keyframes pulse-expand {
    0% {
      transform: scale(1);
      opacity: 1;
    }
    100% {
      transform: scale(1.6);
      opacity: 0;
    }
  }

  /* ── Wake Word Button ── */
  .wake-btn {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 4px 10px;
    height: 32px;
    border-radius: var(--radius-pill);
    border: 1px solid var(--border);
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    cursor: pointer;
    font-size: var(--text-sm);
    font-weight: 500;
    transition:
      color var(--dur-fast) ease,
      border-color var(--dur-fast) ease,
      background var(--dur-fast) ease;
    white-space: nowrap;
    flex-shrink: 0;
  }

  .wake-btn:hover {
    border-color: var(--accent-line);
    color: var(--text-primary);
    background: var(--accent-muted);
  }

  .wake-btn.active {
    border-color: color-mix(in srgb, var(--success) 50%, transparent);
    background: var(--success-bg);
    color: var(--success);
  }

  @keyframes gentle-glow {
    0%,
    100% {
    }
    50% {
    }
  }

  .wave-icon {
    width: 14px;
    height: 14px;
  }

  .wake-label {
    letter-spacing: 0.3px;
  }

  .wake-btn.disabled {
    opacity: 0.3;
    cursor: not-allowed;
  }

  /* ── Speaking Indicator ── */
  .speak-indicator {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border-radius: 50%;
    border: 1px solid color-mix(in srgb, var(--accent) 30%, transparent);
    background: color-mix(in srgb, var(--accent) 8%, transparent);
    cursor: pointer;
    flex-shrink: 0;
  }

  .speak-bars {
    display: flex;
    align-items: center;
    gap: 2px;
    height: 14px;
  }

  .bar {
    display: block;
    width: 2px;
    background: color-mix(in srgb, var(--accent) 80%, transparent);
    border-radius: 1px;
    animation: speak-bar 0.6s ease-in-out infinite;
  }

  .bar:nth-child(1) {
    height: 4px;
    animation-delay: 0s;
  }
  .bar:nth-child(2) {
    height: 8px;
    animation-delay: 0.1s;
  }
  .bar:nth-child(3) {
    height: 12px;
    animation-delay: 0.2s;
  }
  .bar:nth-child(4) {
    height: 8px;
    animation-delay: 0.3s;
  }
  .bar:nth-child(5) {
    height: 4px;
    animation-delay: 0.4s;
  }

  @keyframes speak-bar {
    0%,
    100% {
      transform: scaleY(1);
    }
    50% {
      transform: scaleY(0.3);
    }
  }

  /* ── Transcript Preview ── */
  .input-offer {
    margin-left: 0.5rem;
    padding: 0.15rem 0.5rem;
    border: 1px solid var(--accent, currentColor);
    border-radius: 6px;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }

  .transcript-preview {
    position: absolute;
    bottom: calc(100% + 8px);
    left: 50%;
    transform: translateX(-50%);
    background: var(--bg-primary);
    border: 1px solid color-mix(in srgb, var(--accent) 20%, transparent);
    border-radius: 8px;
    padding: 8px 14px;
    font-size: 12px;
    max-width: 300px;
    backdrop-filter: blur(12px);
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.3);
    z-index: 100;
  }

  .transcript-preview .final {
    color: var(--text-primary);
  }

  .transcript-preview .interim {
    color: var(--accent);
    font-style: italic;
  }

  /* On the empty conversation the words are read from across a desk: 20 px, upright, the state word small beside
     them. With a conversation on screen the preview stays the small caption above. */
  .transcript-preview.stage {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 12px;
    bottom: calc(100% + 20px);
    max-width: min(720px, calc(100vw - 48px));
    padding: 12px 18px;
    font-size: var(--text-xl);
    line-height: 1.35;
  }

  .transcript-preview.stage .interim {
    color: var(--text-primary);
    font-style: normal;
  }

  .transcript-preview.stage .holding {
    font-size: var(--text-sm);
  }

  .said-state {
    flex: none;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--accent);
  }

  .voice-error {
    font-size: 10px;
    color: var(--danger);
    max-width: 160px;
    text-align: center;
  }
</style>
