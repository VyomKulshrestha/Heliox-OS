<script lang="ts">
  import { ShieldAlert, ShieldCheck } from "@lucide/svelte";
  import { settings, settingsLoadErrors, type SettingsSaveResult } from "../stores/settings";
  import SpeechModels from "./SpeechModels.svelte";
  import LazyPanel from "./LazyPanel.svelte";
  import WakeTeach from "./WakeTeach.svelte";
  import FollowUpCounts from "./FollowUpCounts.svelte";
  import Acknowledge from "./Acknowledge.svelte";
  import AskWhenUnsure from "./AskWhenUnsure.svelte";
  import Disagree from "./Disagree.svelte";
  import FaceChoice from "./FaceChoice.svelte";
  import ProfileSharing from "./ProfileSharing.svelte";
  import TalkModel from "./TalkModel.svelte";
  import PlannerModel from "./PlannerModel.svelte";
  import BudgetSpent from "./BudgetSpent.svelte";
  import RecogniserStoppedRow from "./RecogniserStoppedRow.svelte";
  import SpeechDriverErrorsRow from "./SpeechDriverErrorsRow.svelte";
  import LocalVoices from "./LocalVoices.svelte";
  import { pocketVoicesOffered } from "../firstRun";
  import { _, locale } from "svelte-i18n";
  import { session } from "../stores/session";
  import { call, requireOkResult, requireResultStatus, type DaemonStatusResult } from "../api/daemon";
  import { invoke } from "../api/invoke";
  import { isPermissionGranted, requestPermission, sendNotification } from "@tauri-apps/plugin-notification";
  import ConfirmPrompt from "./ConfirmPrompt.svelte";
  import { getSharedGestureCalibrationStore } from "../gesture/calibration";
  import { gazeRuntime, resetGazeRuntime } from "../stores/gazeRuntime";
  import {
    defaultHotkey,
    displayHotkey,
    hotkeyFailureMessage,
    isNativeTauriRuntime,
    normalizeHotkeyValue,
    toTauriHotkey,
    type HotkeyStatus,
  } from "../hotkey";
  import { companion } from "../stores/companion";
  import { NOT_CHANGED } from "../api/configSync";

  let {
    onOpenCommand = () => {},
  }: {
    onOpenCommand?: () => void;
  } = $props();

  let pendingConfirm = $state<{ message: string; danger: boolean; onConfirm: () => void } | null>(null);

  function askConfirm(message: string, onConfirm: () => void, danger = false) {
    pendingConfirm = { message, danger, onConfirm };
  }

  function resolveConfirm(accepted: boolean) {
    const action = pendingConfirm?.onConfirm;
    pendingConfirm = null;
    if (accepted && action) action();
  }
  let settingsNotice = $state<{ text: string; kind: "error" | "info" } | null>(null);
  let settingsNoticeTimer: ReturnType<typeof setTimeout> | null = null;
  let lastSaveMessage = "";
  // The last save took a protection away and the person did not approve it in the daemon's dialog.
  let lastSaveCancelled = false;

  function showSettingsNotice(text: string, kind: "error" | "info") {
    settingsNotice = { text, kind };
    if (settingsNoticeTimer) clearTimeout(settingsNoticeTimer);
    settingsNoticeTimer = setTimeout(() => (settingsNotice = null), kind === "error" ? 8000 : 6000);
  }

  function notChanged(subject: string): string {
    if (lastSaveCancelled) return NOT_CHANGED;
    return `${subject} was not changed: ${lastSaveMessage || "the daemon could not confirm it."}`;
  }

  /**
   * Save daemon-backed settings. When the daemon refuses, the input goes back to the saved
   * value and the reason is shown (in the caller's own toast when `quiet`). A change that takes a protection away
   * waits for the person's approval in the daemon's dialog; when they do not approve it, the input goes back too and
   * the panel says only "Not changed.", as information.
   */
  async function saveSetting(
    section: string,
    values: Record<string, unknown>,
    options: { event?: Event; quiet?: boolean } = {},
  ): Promise<boolean> {
    const key = Object.keys(values)[0];
    const saved: Record<string, unknown> = section === "" ? ($settings as any) : (($settings as any)[section] ?? {});
    const previous = key === undefined ? undefined : saved[key];
    const result: SettingsSaveResult = await settings.updateSectionDetailed(section, values);
    lastSaveMessage = result.message;
    lastSaveCancelled = Boolean(result.cancelled);
    if (!result.ok) {
      const input = options.event?.target;
      if (previous !== undefined && (input instanceof HTMLInputElement || input instanceof HTMLSelectElement)) {
        if (input instanceof HTMLInputElement && input.type === "checkbox") input.checked = Boolean(previous);
        else input.value = String(previous);
      }
      if (options.quiet) return false;
      if (result.cancelled) showSettingsNotice(NOT_CHANGED, "info");
      else showSettingsNotice(`Not saved: ${result.message}`, "error");
      return false;
    }
    if (result.restartRequired) showSettingsNotice("Saved. Restart Heliox for this change to take effect.", "info");
    return true;
  }

  let apiKeyInput = $state("");
  let apiKeySaved = $state(false);
  let apiKeySaving = $state(false);
  let apiKeyError = $state("");
  let storedApiKeyProviders = $state<string[]>([]);

  async function refreshStoredApiKeys() {
    try {
      const result = await call<{ status: string; providers?: string[] }>("list_api_keys");
      storedApiKeyProviders = result?.status === "ok" && Array.isArray(result.providers) ? result.providers : [];
    } catch {
      storedApiKeyProviders = [];
    }
  }

  $effect(() => {
    void refreshStoredApiKeys();
  });
  let rootToast = $state("");
  let rootToastType = $state<"success" | "warning" | "quiet">("success");
  let rootSaving = $state(false);
  let elevationRequesting = $state(false);
  let elevationMessage = $state("");
  let rootRuntime = $state<{
    status: "ok";
    root_policy_enabled: boolean;
    process_elevated: boolean;
    platform: string;
    detail: string;
  } | null>(null);
  let snapshotSaving = $state(false);
  let snapshotToast = $state("");
  let snapshotRuntime = $state<{
    status: "ok";
    enabled: boolean;
    backend: string;
    available: boolean;
    ready: boolean;
    detail: string;
    retention_supported: boolean;
    retention_count: number;
    retention_detail: string;
  } | null>(null);
  let dryRunSaving = $state(false);
  let dryRunToast = $state("");
  let previewSaving = $state(false);
  let undoSaving = $state(false);
  let undoToast = $state("");
  let previewToast = $state("");
  let typedDecisionSaving = $state(false);
  let typedDecisionToast = $state("");
  let typedDecisionPaths = $state({ artifact_dir: "", report_path: "" });
  let gestureCursorToast = $state("");
  let visionToast = $state("");
  let gestureCalibrationToast = $state("");
  let voiceCalibrationToast = $state("");
  let speechToast = $state("");
  let speechSaving = $state(false);
  let speechTesting = $state(false);
  let recognitionTesting = $state(false);
  let audioInputDevices = $state<
    Array<{
      id: string;
      name: string;
      hostapi: string;
      is_default: boolean;
    }>
  >([]);
  let audioInputMessage = $state("");

  $effect(() => {
    if ($locale) {
      localStorage.setItem("locale", $locale);
    }
  });

  const savedArtifactDir = $derived($settings.typed_decision?.artifact_dir || "");
  const savedReportPath = $derived($settings.typed_decision?.report_path || "");
  $effect(() => {
    typedDecisionPaths = { artifact_dir: savedArtifactDir, report_path: savedReportPath };
  });

  let hotkeyInput = $state("");
  // The registered shortcut in Tauri's spelling; the input and labels show it in this system's key names.
  let activeHotkey = $state("");
  let hotkeySaved = $state(false);
  let hotkeyError = $state("");
  const hotkeySupported = isNativeTauriRuntime();

  let availableOllamaModels = $state<string[]>([]);
  type SubscriptionStatus = {
    status?: string;
    provider: string;
    installed: boolean;
    authenticated: boolean;
    subscription: boolean;
    version?: string;
    message: string;
    last_usage?: Record<string, number>;
    session_usage?: Record<string, number>;
  };
  let subscriptionStatus = $state<SubscriptionStatus | null>(null);
  let subscriptionStatusLoading = $state(false);
  let subscriptionActionMessage = $state("");

  $effect(() => {
    call("list_ollama_models")
      .then((raw) => {
        const result = requireOkResult(
          raw as DaemonStatusResult & { models?: string[] },
          "Ollama model discovery is unavailable.",
        );
        if (!Array.isArray(result.models)) throw new Error("Ollama model discovery is incomplete.");
        availableOllamaModels = result.models;
      })
      .catch((error) => {
        availableOllamaModels = [];
        console.error(error);
      });
  });

  const subscriptionProvider = $derived($settings.model.subscription_provider);
  $effect(() => {
    void refreshSubscriptionStatus(subscriptionProvider, false);
  });

  // Load the current hotkey when component mounts
  invoke("get_hotkey")
    .then((val) => {
      activeHotkey = normalizeHotkeyValue(val);
      hotkeyInput = displayHotkey(activeHotkey);
    })
    .catch(() => {
      hotkeyInput = displayHotkey(defaultHotkey());
      hotkeyError = "Could not read the active system shortcut.";
    });
  // A shortcut that failed to register at startup (taken by another app) is said here, not only on stderr.
  if (hotkeySupported) {
    invoke<HotkeyStatus>("get_hotkey_status")
      .then((status) => {
        const failure = hotkeyFailureMessage(status);
        if (failure) hotkeyError = failure;
      })
      .catch(() => {
        /* older desktop builds have no status command */
      });
  }

  async function saveHotkey() {
    hotkeyError = "";
    if (!hotkeySupported) {
      hotkeyError = "Open Heliox as the desktop app to register a system-wide shortcut.";
      return;
    }
    const trimmed = toTauriHotkey(hotkeyInput);
    if (!trimmed) {
      hotkeyError = `Enter a shortcut such as ${displayHotkey(defaultHotkey())} or ${displayHotkey("Alt+H")}.`;
      return;
    }
    try {
      await invoke("set_hotkey", { shortcut: trimmed });
      await settings.updateSection("", { hotkey: trimmed });
      activeHotkey = trimmed;
      hotkeyInput = displayHotkey(trimmed);
      hotkeySaved = true;
      setTimeout(() => (hotkeySaved = false), 3000);
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      hotkeyError = detail
        ? `Shortcut was not changed: ${detail}`
        : `Invalid shortcut. Try ${displayHotkey(defaultHotkey())} or ${displayHotkey("Alt+H")}.`;
    }
  }

  async function refreshRootRuntime() {
    try {
      rootRuntime = requireOkResult(
        (await call("get_security_status")) as DaemonStatusResult,
        "Security runtime status is unavailable.",
      ) as typeof rootRuntime;
    } catch {
      rootRuntime = null;
    }
  }

  $effect(() => {
    refreshRootRuntime();
    const retry = setInterval(() => {
      if (!rootRuntime?.process_elevated) refreshRootRuntime();
    }, 2000);
    return () => clearInterval(retry);
  });

  async function refreshSnapshotRuntime() {
    try {
      snapshotRuntime = requireOkResult(
        (await call("get_snapshot_status")) as DaemonStatusResult,
        "Snapshot runtime status is unavailable.",
      ) as typeof snapshotRuntime;
    } catch {
      snapshotRuntime = null;
    }
  }

  $effect(() => {
    refreshSnapshotRuntime();
    const retry = setInterval(() => {
      if (!snapshotRuntime?.ready) refreshSnapshotRuntime();
    }, 2000);
    return () => clearInterval(retry);
  });

  $effect(() => {
    if (elevationRequesting && rootRuntime?.process_elevated) {
      elevationRequesting = false;
      elevationMessage = "Administrator mode is active. Snapshot protection is refreshing.";
      refreshSnapshotRuntime();
    }
  });

  async function requestAdministratorRestart() {
    if (elevationRequesting) return;
    elevationRequesting = true;
    elevationMessage = "Waiting for the Windows UAC prompt. Choose Yes to continue.";

    try {
      const result = await call<{ status: string; message: string }>("restart_elevated");
      elevationMessage = result.message;
      if (result.status !== "prompted") {
        elevationRequesting = false;
      }
    } catch (err) {
      elevationRequesting = false;
      elevationMessage =
        err instanceof Error
          ? `Administrator restart failed: ${err.message}`
          : "Administrator restart failed. The existing daemon is still running.";
    }
  }

  async function applyRootToggle(turningOn: boolean) {
    rootSaving = true;
    const synced = await saveSetting("security", { root_enabled: turningOn }, { quiet: true });
    rootSaving = false;

    if (!synced) {
      rootToast = notChanged("Root policy");
      rootToastType = lastSaveCancelled ? "quiet" : "warning";
      setTimeout(() => (rootToast = ""), 5000);
      return;
    }

    await refreshRootRuntime();
    if (turningOn) {
      rootToast = rootRuntime?.process_elevated
        ? "Root policy enabled. Administrator/root privileges are detected."
        : "Root policy enabled. OS elevation is not detected; protected operations may still be denied.";
      rootToastType = "warning";
    } else {
      rootToast = "Root policy disabled. Root-tier actions are blocked by Heliox.";
      rootToastType = "success";
    }
    setTimeout(() => (rootToast = ""), 5000);
  }

  // Turning root on asks once, in the daemon's own approval dialog; the toggle moves only when it is approved.
  function toggleRoot() {
    if (rootSaving) return;
    void applyRootToggle(!$settings.security.root_enabled);
  }

  async function applyAutoSnapshotToggle(turningOn: boolean) {
    snapshotSaving = true;
    const synced = await saveSetting("security", { snapshot_on_destructive: turningOn }, { quiet: true });
    snapshotSaving = false;

    if (!synced) {
      snapshotToast = notChanged("Auto-Snapshot");
      setTimeout(() => (snapshotToast = ""), 5000);
      return;
    }

    await refreshSnapshotRuntime();
    snapshotToast = turningOn
      ? snapshotRuntime?.ready
        ? "Auto-Snapshot enabled. The snapshot backend is ready."
        : "Auto-Snapshot enabled, but its backend is not ready. Destructive actions will be blocked."
      : "Auto-Snapshot disabled. Confirmed destructive actions can run without a rollback point.";
    setTimeout(() => (snapshotToast = ""), 5000);
  }

  // Turning it off asks once, in the daemon's own approval dialog.
  function toggleAutoSnapshot() {
    if (snapshotSaving) return;
    void applyAutoSnapshotToggle(!$settings.security.snapshot_on_destructive);
  }

  function snapshotBackendLabel(backend: string): string {
    if (backend === "windows_restore_point") return "Windows Restore Point";
    if (backend === "btrfs") return "Btrfs";
    if (backend === "timeshift") return "Timeshift";
    return "No backend";
  }

  async function applyDryRunToggle(turningOn: boolean) {
    dryRunSaving = true;
    const synced = await saveSetting("security", { dry_run: turningOn }, { quiet: true });
    dryRunSaving = false;

    if (!synced) {
      dryRunToast = notChanged("Dry Run");
      setTimeout(() => (dryRunToast = ""), 5000);
      return;
    }

    dryRunToast = turningOn
      ? "Dry Run enabled. Plans will be simulated and audited without executing actions."
      : "Dry Run disabled. Future approved plans can change the OS, files, and processes.";
    setTimeout(() => (dryRunToast = ""), 5000);
  }

  // Turning it off asks once, in the daemon's own approval dialog.
  function toggleDryRun() {
    if (dryRunSaving) return;
    void applyDryRunToggle(!$settings.security.dry_run);
  }

  function setMode(mode: string) {
    void saveSetting("model", { mode });
  }

  function setProvider(provider: string) {
    void saveSetting("model", { provider });
  }

  function setCloudProvider(cloud_provider: string) {
    void saveSetting("model", { cloud_provider, cloud_model: "", provider: "cloud" });
  }

  async function setSubscriptionProvider(subscription_provider: "codex" | "claude") {
    subscriptionStatus = null;
    subscriptionActionMessage = "";
    const saved = await saveSetting("model", {
      provider: "subscription",
      subscription_provider,
      subscription_model: "",
    });
    await refreshSubscriptionStatus(saved ? subscription_provider : $settings.model.subscription_provider, true);
  }

  function updateSubscriptionModel(e: Event) {
    void saveSetting("model", { subscription_model: (e.target as HTMLInputElement).value.trim() }, { event: e });
  }

  function updateSubscriptionTimeout(e: Event) {
    const value = Number.parseInt((e.target as HTMLInputElement).value, 10);
    if (Number.isFinite(value)) saveSetting("model", { subscription_timeout_seconds: value }, { event: e });
  }

  function updateSubscriptionPromptCap(e: Event) {
    const value = Number.parseInt((e.target as HTMLInputElement).value, 10);
    if (Number.isFinite(value)) saveSetting("model", { subscription_max_prompt_chars: value }, { event: e });
  }

  async function refreshSubscriptionStatus(provider = $settings.model.subscription_provider, refresh = true) {
    subscriptionStatusLoading = true;
    subscriptionActionMessage = "";
    try {
      subscriptionStatus = requireOkResult(
        await call<SubscriptionStatus>("subscription_status", { provider, refresh }),
        "Subscription status is unavailable.",
      );
    } catch (error) {
      subscriptionStatus = {
        provider,
        installed: false,
        authenticated: false,
        subscription: false,
        message: error instanceof Error ? error.message : "Cannot connect to the Heliox daemon.",
      };
    } finally {
      subscriptionStatusLoading = false;
    }
  }

  async function startSubscriptionLogin() {
    subscriptionActionMessage = "";
    try {
      const result = requireResultStatus(
        await call<{ status?: string; message?: string; error?: string }>("subscription_login", {
          provider: $settings.model.subscription_provider,
        }),
        "started",
        "The official subscription sign-in flow did not start.",
      );
      subscriptionActionMessage = result.message ?? "";
    } catch (error) {
      subscriptionActionMessage = error instanceof Error ? error.message : "Could not start the official sign-in flow.";
    }
  }

  // Only Pocket voices whose terms allow any use and that were listened to (speech_models.json, voice_terms), plus the
  // one already speaking.
  const pocketTtsVoices = $derived(
    pocketVoicesOffered($settings.voice?.tts_engine === "pocket_tts" ? ($settings.voice?.tts_voice ?? "") : ""),
  );
  const kokoroTtsVoices = [
    "af_heart",
    "af_bella",
    "af_nicole",
    "af_sarah",
    "af_sky",
    "am_adam",
    "am_michael",
    "bf_emma",
    "bf_isabella",
    "bm_george",
    "bm_lewis",
  ];

  async function refreshAudioInputDevices() {
    try {
      const result = await call<{
        status?: string;
        error?: string;
        devices: Array<{
          id: string;
          name: string;
          hostapi: string;
          is_default: boolean;
        }>;
        message?: string;
      }>("list_audio_input_devices");
      requireOkResult(result, "Microphone inputs are unavailable.");
      if (!Array.isArray(result.devices)) throw new Error("Microphone input status is incomplete.");
      audioInputDevices = result.devices ?? [];
      audioInputMessage = result.message ?? "";
    } catch (err) {
      audioInputDevices = [];
      audioInputMessage = err instanceof Error ? err.message : "Could not enumerate microphone inputs.";
    }
  }

  $effect(() => {
    refreshAudioInputDevices();
  });

  async function updateAudioInput(e: Event) {
    const val = (e.target as HTMLInputElement).value;
    speechSaving = true;
    const synced = await saveSetting("voice", { input_device: val }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced
      ? "Microphone input saved. An active listener was refreshed automatically."
      : notChanged("Microphone input");
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function updateSpeechRecognition(e: Event) {
    const target = e.target as HTMLSelectElement;
    speechSaving = true;
    const synced = await saveSetting("voice", { [target.name]: target.value }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced ? "Speech recognition setting saved." : notChanged("Speech recognition");
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function toggleLightOnSmallMemory(e: Event) {
    const next = !($settings.voice?.light_on_small_memory ?? true);
    speechSaving = true;
    const synced = await saveSetting("voice", { light_on_small_memory: next }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced
      ? next
        ? "On a computer with little memory, Heliox speaks with the system voice."
        : "Heliox uses its own voice on every computer, when enough memory is free."
      : notChanged("Voice on computers with little memory");
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function toggleSpeakAloud(e: Event) {
    const next = !($settings.voice?.speak_aloud ?? true);
    speechSaving = true;
    const synced = await saveSetting("voice", { speak_aloud: next }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced
      ? next
        ? "Heliox speaks aloud again."
        : "Heliox stays silent: everything it says is shown here as text."
      : notChanged("Speak aloud");
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function updateTtsEngine(e: Event) {
    const val = (e.target as HTMLInputElement).value;
    const ttsVoice =
      val === "kokoro_tts" ? "af_heart" : val === "pocket_tts" ? "alba" : ($settings.voice?.tts_voice ?? "af_heart");
    speechSaving = true;
    const synced = await saveSetting("voice", { tts_engine: val, tts_voice: ttsVoice }, { quiet: true, event: e });
    speechSaving = false;
    const engineName = val === "kokoro_tts" ? "Kokoro TTS" : val === "pocket_tts" ? "Pocket TTS" : "OS Voice";
    speechToast = synced ? `Speech engine changed to ${engineName}.` : notChanged("Speech engine");
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function updateTtsVoice(e: Event) {
    const val = (e.target as HTMLInputElement).value;
    speechSaving = true;
    const synced = await saveSetting("voice", { tts_voice: val }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced ? `TTS voice changed to ${val}.` : notChanged("Speech voice");
    setTimeout(() => (speechToast = ""), 5000);
  }

  const onWindows = typeof navigator !== "undefined" && navigator.platform.startsWith("Win");
  const OUTPUT_INTERFACE_SAVED: Record<string, string> = {
    auto: "Heliox picks the sound output itself.",
    wasapi: "Heliox speaks through WASAPI.",
    classic: "Heliox speaks through Classic (MME).",
  };

  async function updateOutputInterface(e: Event) {
    const val = (e.target as HTMLSelectElement).value;
    speechSaving = true;
    const synced = await saveSetting("voice", { output_interface: val }, { quiet: true, event: e });
    speechSaving = false;
    speechToast = synced ? OUTPUT_INTERFACE_SAVED[val] : notChanged("Sound output");
    setTimeout(() => (speechToast = ""), 5000);
  }

  function testConfiguredVoice() {
    speechTesting = true;
    speechToast = "Testing the configured daemon voice…";
    companion.speak({
      channel: "user_speech",
      text: "Heliox voice is ready.",
      dedupeKey: `voice-test:${Date.now()}`,
      onEnd: () => {
        speechTesting = false;
        speechToast = "Voice test completed.";
        setTimeout(() => (speechToast = ""), 5000);
      },
      onError: () => {
        speechTesting = false;
        speechToast = "Voice test failed in both the daemon and browser fallback.";
        setTimeout(() => (speechToast = ""), 5000);
      },
    });
  }

  function stopConfiguredVoice() {
    companion.stopAll();
    speechTesting = false;
    speechToast = "Voice test stopped.";
    setTimeout(() => (speechToast = ""), 5000);
  }

  async function testSpeechRecognition() {
    recognitionTesting = true;
    speechToast = "Listening now—say one short phrase. It will not be executed.";
    try {
      const result = requireOkResult(
        await call<{
          status: string;
          message?: string;
          transcript?: string;
          language?: string;
          latency_ms?: number;
        }>("voice_recognition_test", { timeout_seconds: 12 }),
        "The microphone recognition test failed.",
      );
      const language = result.language ? ` · ${result.language}` : "";
      const latency = typeof result.latency_ms === "number" ? ` · ${result.latency_ms} ms` : "";
      speechToast = `Heard: “${result.transcript ?? ""}”${language}${latency}`;
    } catch (error) {
      speechToast = error instanceof Error ? `Recognition test failed: ${error.message}` : "Recognition test failed.";
    } finally {
      recognitionTesting = false;
      setTimeout(() => (speechToast = ""), 12000);
    }
  }

  function updateGpuLimit(e: Event) {
    const val = parseInt((e.target as HTMLInputElement).value) || 0;
    void saveSetting("model", { gpu_memory_limit_mb: val }, { event: e });
  }

  async function updateRetention(e: Event) {
    const input = e.target as HTMLInputElement;
    const parsed = Number.parseInt(input.value, 10);
    const val = Number.isFinite(parsed) ? Math.min(100, Math.max(1, parsed)) : 10;
    input.value = String(val);
    const synced = await saveSetting("security", { snapshot_retention_count: val }, { quiet: true, event: e });
    snapshotToast = synced ? `Snapshot retention saved at ${val}.` : notChanged("Snapshot retention");
    setTimeout(() => (snapshotToast = ""), 5000);
  }

  function updateScreenVisionInterval(e: Event) {
    const rawValue = Number((e.target as HTMLInputElement).value);
    if (!Number.isFinite(rawValue)) return;
    const capture_interval_seconds = Math.min(60, Math.max(0.5, rawValue));
    void saveSetting("screen_vision", { capture_interval_seconds }, { event: e });
  }

  // Gesture cursor control drives the real OS mouse cursor - default off,
  // must be an explicit opt-in via this toggle (never silently enabled).
  async function toggleGestureCursor() {
    const turningOn = !$settings.gesture_cursor?.enabled;
    const synced = await saveSetting(
      "gesture_cursor",
      {
        enabled: turningOn,
      },
      { quiet: true },
    );
    gestureCursorToast = synced
      ? turningOn
        ? "Gesture Cursor enabled. Start the camera and explicitly enter Cursor Mode to control the pointer."
        : "Gesture Cursor disabled. Any active Cursor Mode was stopped."
      : notChanged("Gesture Cursor");
    setTimeout(() => (gestureCursorToast = ""), 5000);
  }

  async function toggleGazeTracking() {
    const turningOn = !$settings.vision?.gaze_tracking_enabled;
    const synced = await saveSetting(
      "vision",
      {
        gaze_tracking_enabled: turningOn,
      },
      { quiet: true },
    );
    if (synced && !turningOn) resetGazeRuntime();
    visionToast = synced
      ? turningOn
        ? "Gaze tracking enabled. Active camera controls switch to the compatible 3D backend automatically."
        : "Gaze tracking disabled. Active camera controls reconcile automatically."
      : notChanged("Gaze tracking");
    setTimeout(() => (visionToast = ""), 5000);
  }

  async function toggleEnhanced3DHandTracking() {
    const turningOn = $settings.vision?.mediapipe_backend !== "tasks";
    const synced = await saveSetting(
      "vision",
      {
        mediapipe_backend: turningOn ? "tasks" : "legacy",
      },
      { quiet: true },
    );
    visionToast = synced
      ? turningOn
        ? "Enhanced 3D hand tracking enabled. Active camera controls restart automatically."
        : $settings.vision?.gaze_tracking_enabled
          ? "Compatibility mode saved, but gaze still requires 3D tracking while both features are active."
          : "2D compatibility mode enabled. Active camera controls restart automatically."
      : notChanged("Camera tracking");
    setTimeout(() => (visionToast = ""), 5000);
  }

  // "Simulate before executing" preview adds real latency (a screenshot +
  // VLM call, plus a real dry-run browser tab for browser actions) before
  // every autonomous action - default off, explicit opt-in like gesture_cursor.
  async function togglePreview() {
    if (previewSaving) return;
    const turningOn = !$settings.preview?.enabled;
    previewSaving = true;
    const synced = await saveSetting("preview", { enabled: turningOn }, { quiet: true });
    previewSaving = false;
    previewToast = synced
      ? turningOn
        ? "Preview gate enabled. Autonomous actions now require a real preview and approval."
        : "Preview gate disabled."
      : notChanged("Preview");
    setTimeout(() => (previewToast = ""), 5000);
  }

  async function toggleUndo() {
    if (undoSaving) return;
    const turningOn = !$settings.undo?.enabled;
    undoSaving = true;
    const synced = await saveSetting("undo", { enabled: turningOn }, { quiet: true });
    undoSaving = false;
    undoToast = synced
      ? turningOn
        ? $_("settings.undo_on_toast")
        : $_("settings.undo_off_toast")
      : notChanged("Undo");
    setTimeout(() => (undoToast = ""), 5000);
  }

  // Heliox asks in its own approval dialog, saying how much will be deleted: one click here.
  async function clearUndoHistory() {
    undoSaving = true;
    try {
      const res = (await call("undo_clear", {})) as { status: string; message?: string };
      undoToast =
        res.status === "ok"
          ? $_("settings.undo_cleared")
          : res.status === "cancelled"
            ? "Nothing was deleted."
            : (res.message ?? $_("settings.undo_clear_failed"));
    } catch (err) {
      undoToast = String(err instanceof Error ? err.message : err);
    } finally {
      undoSaving = false;
    }
    setTimeout(() => (undoToast = ""), 5000);
  }

  async function saveTypedDecisionPaths() {
    if (typedDecisionSaving) return;
    typedDecisionSaving = true;
    const saved = await saveSetting(
      "typed_decision",
      {
        artifact_dir: typedDecisionPaths.artifact_dir.trim(),
        report_path: typedDecisionPaths.report_path.trim(),
      },
      { quiet: true },
    );
    typedDecisionSaving = false;
    typedDecisionToast = saved
      ? "Local model paths saved. Scoring still requires explicit enablement."
      : `Paths were not saved: ${lastSaveMessage}`;
    setTimeout(() => (typedDecisionToast = ""), 5000);
  }

  async function toggleTypedDecision() {
    if (typedDecisionSaving) return;
    const turningOn = !$settings.typed_decision?.enabled;
    if (turningOn && (!typedDecisionPaths.artifact_dir.trim() || !typedDecisionPaths.report_path.trim())) {
      typedDecisionToast = "Set and save the local artifact directory and report file before enabling.";
      setTimeout(() => (typedDecisionToast = ""), 5000);
      return;
    }
    typedDecisionSaving = true;
    const saved = await saveSetting(
      "typed_decision",
      {
        enabled: turningOn,
        ...(turningOn
          ? {
              artifact_dir: typedDecisionPaths.artifact_dir.trim(),
              report_path: typedDecisionPaths.report_path.trim(),
            }
          : {}),
      },
      { quiet: true },
    );
    typedDecisionSaving = false;
    typedDecisionToast = saved
      ? turningOn
        ? "Research-only scoring enabled. The model loads on its first MCP request."
        : "Scoring disabled and its model released from GPU memory."
      : notChanged("The setting");
    setTimeout(() => (typedDecisionToast = ""), 5000);
  }

  async function updateGestureCursorSensitivity(e: Event) {
    const rawValue = Number((e.target as HTMLInputElement).value);
    if (!Number.isFinite(rawValue)) return;
    const sensitivity = Math.min(3, Math.max(0.1, rawValue));
    (e.target as HTMLInputElement).value = String(sensitivity);
    const synced = await saveSetting("gesture_cursor", { sensitivity }, { quiet: true, event: e });
    gestureCursorToast = synced ? `Cursor sensitivity saved at ${sensitivity}.` : notChanged("Sensitivity");
    setTimeout(() => (gestureCursorToast = ""), 5000);
  }

  async function updateGestureCursorBlend(e: Event) {
    const rawValue = Number((e.target as HTMLInputElement).value);
    if (!Number.isFinite(rawValue)) return;
    const blend = Math.min(1, Math.max(0, rawValue));
    (e.target as HTMLInputElement).value = String(blend);
    const synced = await saveSetting("gesture_cursor", { blend }, { quiet: true, event: e });
    gestureCursorToast = synced ? `Prediction blend saved at ${blend}.` : notChanged("Prediction blend");
    setTimeout(() => (gestureCursorToast = ""), 5000);
  }

  // Shared with GestureControl so Reset changes the thresholds used by an
  // active camera immediately, and learned sample counts update live.
  const gestureCalibration = getSharedGestureCalibrationStore();
  let gestureCalibrationSnapshot = $state(gestureCalibration.getSnapshot());

  $effect(() => {
    return gestureCalibration.subscribe((snapshot) => {
      gestureCalibrationSnapshot = snapshot;
    });
  });

  async function toggleGestureCalibration() {
    const turningOn = !$settings.adaptive_calibration?.gesture_enabled;
    const synced = await saveSetting(
      "adaptive_calibration",
      {
        gesture_enabled: turningOn,
      },
      { quiet: true },
    );
    gestureCalibrationToast = synced
      ? turningOn
        ? "Adaptive gesture calibration enabled."
        : "Adaptive gesture calibration paused."
      : notChanged("Calibration");
    setTimeout(() => (gestureCalibrationToast = ""), 5000);
  }

  function resetGestureCalibration() {
    askConfirm(
      "RESET LEARNED GESTURE CALIBRATION?\n\nThis permanently removes the personalized pinch and thumb thresholds learned in this browser.",
      () => {
        gestureCalibration.reset();
        gestureCalibrationToast = "Learned gesture calibration cleared. Shipped thresholds are active.";
        setTimeout(() => (gestureCalibrationToast = ""), 5000);
      },
      true,
    );
  }

  let voiceVariants = $state<{ text: string; confirmed_count: number }[]>([]);
  let voicePromotionThreshold = $state(5);
  let voiceVariantsAvailable = $state(false);

  async function loadVoiceVariants() {
    try {
      const res = requireOkResult(
        (await call("list_wake_variants")) as DaemonStatusResult & {
          variants?: { text: string; confirmed_count: number }[];
          promotion_threshold?: number;
        },
        "Wake-word calibration status is unavailable.",
      );
      if (!Array.isArray(res.variants)) throw new Error("Wake-word calibration status is incomplete.");
      voiceVariants = res.variants;
      voicePromotionThreshold = res.promotion_threshold ?? 5;
      voiceVariantsAvailable = true;
    } catch {
      voiceVariants = [];
      voiceVariantsAvailable = false;
    }
  }

  $effect(() => {
    loadVoiceVariants();
    const refresh = setInterval(loadVoiceVariants, 5000);
    return () => clearInterval(refresh);
  });

  async function toggleVoiceCalibration() {
    const turningOn = !$settings.adaptive_calibration?.voice_wake_word_enabled;
    const synced = await saveSetting("adaptive_calibration", { voice_wake_word_enabled: turningOn }, { quiet: true });
    voiceCalibrationToast = synced
      ? turningOn
        ? "Adaptive wake-word matching enabled."
        : "Adaptive wake-word matching disabled."
      : notChanged("Wake-word calibration");
    setTimeout(() => (voiceCalibrationToast = ""), 5000);
  }

  async function applyVoiceCalibrationReset() {
    try {
      requireOkResult(
        await call<DaemonStatusResult>("reset_wake_calibration"),
        "The daemon did not reset learned wake-word variants.",
      );
      voiceVariants = [];
      voiceCalibrationToast = "Learned wake-word variants cleared from the live listener and disk.";
    } catch {
      voiceCalibrationToast = "Wake-word variants were not cleared because the daemon could not confirm it.";
    }
    setTimeout(() => (voiceCalibrationToast = ""), 5000);
  }

  function resetVoiceCalibration() {
    askConfirm(
      "RESET LEARNED WAKE WORDS?\n\nThis permanently removes every personalized wake-word variant from the live listener and disk.",
      () => void applyVoiceCalibrationReset(),
      true,
    );
  }

  function updateOllamaModel(e: Event) {
    const val = (e.target as HTMLInputElement).value;
    void saveSetting("model", { ollama_model: val }, { event: e });
  }

  async function saveApiKey() {
    if (!apiKeyInput.trim()) return;
    const provider = $settings.model.cloud_provider;
    if (!provider) {
      apiKeyError = "Choose a cloud provider above before saving its API key.";
      return;
    }
    apiKeySaving = true;
    apiKeyError = "";
    try {
      const result = await call<{ status: string; message?: string }>("store_api_key", {
        provider,
        api_key: apiKeyInput.trim(),
      });
      if (result.status !== "ok") {
        throw new Error(result.message || "The daemon did not confirm secure API-key storage.");
      }
      apiKeySaved = true;
      apiKeyInput = "";
      void refreshStoredApiKeys();
      setTimeout(() => {
        apiKeySaved = false;
      }, 3000);
    } catch (err) {
      console.error("Failed to save API key:", err);
      apiKeyError = err instanceof Error ? err.message : "The API key could not be stored securely.";
    } finally {
      apiKeySaving = false;
    }
  }

  // Function to reset all settings to defaults
  function handleReset() {
    askConfirm(
      $_("settings.reset_confirm"),
      async () => {
        const outcome = await settings.reset();
        if (outcome === "cancelled") showSettingsNotice(NOT_CHANGED, "info");
        else if (outcome === "failed") showSettingsNotice("Not reset: the daemon could not confirm it.", "error");
      },
      true,
    );
  }
  function toggleTheme() {
    const currentTheme = $settings.theme || "dark";
    const nextTheme = currentTheme === "dark" ? "light" : "dark";

    // Update the central store root section directly
    // The store's internal side-effects will automatically manage document classes and localStorage synchronization
    settings.updateSection("", { theme: nextTheme });
  }

  let notificationToast = $state("");

  function showNotificationToast(text: string) {
    notificationToast = text;
    setTimeout(() => (notificationToast = ""), 6000);
  }

  async function testNotification() {
    try {
      // Try Tauri native notification first
      let granted = await isPermissionGranted();
      if (!granted) {
        const permission = await requestPermission();
        granted = permission === "granted";
      }
      if (granted) {
        sendNotification({
          title: "Heliox OS",
          body: "Test notification — desktop notifications are working! 🚀",
        });
        return;
      }
    } catch {
      // Tauri plugin not available (running in browser) — fall through
    }

    // Fallback: browser Notification API
    try {
      if (!("Notification" in window)) {
        showNotificationToast("Notifications are not supported in this browser.");
        return;
      }
      let perm = Notification.permission;
      if (perm === "default") {
        perm = await Notification.requestPermission();
      }
      if (perm === "granted") {
        new Notification("Heliox OS", {
          body: "Test notification — desktop notifications are working! 🚀",
          icon: "/favicon.png",
        });
      } else {
        showNotificationToast("Notification permission was denied. Allow it in your browser settings.");
      }
    } catch (err) {
      console.error("Browser notification failed:", err);
      showNotificationToast("The test notification could not be shown. The browser may be blocking popups.");
    }
  }

  type RestrictionKey = "protected_folders" | "protected_packages" | "blocked_commands";

  let newRestrictionEntry = $state<Record<RestrictionKey, string>>({
    protected_folders: "",
    protected_packages: "",
    blocked_commands: "",
  });

  let restrictionSaving = $state(false);

  async function addRestrictionEntry(key: RestrictionKey) {
    const value = newRestrictionEntry[key].trim();
    if (!value || restrictionSaving) return;
    const current = $settings.restrictions?.[key] ?? [];
    if (current.includes(value)) {
      newRestrictionEntry[key] = "";
      return;
    }
    restrictionSaving = true;
    const saved = await saveSetting("restrictions", { [key]: [...current, value] });
    restrictionSaving = false;
    if (saved) newRestrictionEntry[key] = ""; // a refused entry stays in the box to fix
  }

  async function removeRestrictionEntry(key: RestrictionKey, value: string) {
    if (restrictionSaving) return;
    const current = $settings.restrictions?.[key] ?? [];
    restrictionSaving = true;
    await saveSetting("restrictions", { [key]: current.filter((v) => v !== value) });
    restrictionSaving = false;
  }

  const restrictionFields: { key: RestrictionKey; labelKey: string; placeholder: string }[] = [
    { key: "protected_folders", labelKey: "settings.protected_folders", placeholder: "/path/to/folder" },
    { key: "protected_packages", labelKey: "settings.protected_packages", placeholder: "package-name" },
    { key: "blocked_commands", labelKey: "settings.blocked_commands", placeholder: "command-name" },
  ];
</script>

<div class="settings-panel">
  {#if pendingConfirm}
    <ConfirmPrompt
      message={pendingConfirm.message}
      danger={pendingConfirm.danger}
      onconfirm={() => resolveConfirm(true)}
      oncancel={() => resolveConfirm(false)}
    />
  {/if}

  <h2>{$_("settings.title")}</h2>

  {#if $settingsLoadErrors.length > 0}
    <div class="settings-banner settings-banner-error" role="alert">
      <strong>Settings are read-only until config.toml is fixed.</strong>
      Heliox could not read part of its config file and kept a copy next to it. Fix the file (or use Reset below) to save
      changes again.
      <ul>
        {#each $settingsLoadErrors as problem}
          <li><code>{problem}</code></li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if settingsNotice}
    <div
      class="settings-banner"
      class:settings-banner-error={settingsNotice.kind === "error"}
      class:settings-banner-info={settingsNotice.kind === "info"}
      role={settingsNotice.kind === "error" ? "alert" : "status"}
    >
      {settingsNotice.text}
    </div>
  {/if}

  <section class="settings-group">
    <h3>{$_("settings.appearance")}</h3>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.light_mode")}</span>
        <span class="setting-desc">{$_("settings.light_mode_desc")}</span>
      </div>
      <button
        class="toggle"
        class:active={$settings.theme === "light"}
        onclick={toggleTheme}
        aria-label="Toggle Light Mode"
        title="Toggle Light Mode"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.language")}</span>
        <span class="setting-desc">{$_("settings.language_desc")}</span>
      </div>
      <select class="input-md" bind:value={$locale}>
        <option value="en">English</option>
        <option value="hi">Hindi</option>
      </select>
    </div>
    <FaceChoice />
  </section>

  <section class="settings-group">
    <h3>Keyboard Shortcut</h3>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Global Hotkey</span>
        <span class="setting-desc">Summon Heliox from anywhere (default: {displayHotkey(defaultHotkey())})</span>
        <span class="hotkey-status" class:unsupported={!hotkeySupported}>
          {hotkeySupported
            ? `Active system shortcut: ${displayHotkey(activeHotkey || defaultHotkey())}`
            : "Desktop app required — browsers cannot register system-wide shortcuts."}
        </span>
      </div>
      <div class="api-key-row">
        <input
          type="text"
          class="input-md"
          bind:value={hotkeyInput}
          placeholder={displayHotkey(defaultHotkey())}
          aria-label="Global hotkey"
          disabled={!hotkeySupported}
        />
        <button class="btn-save" onclick={saveHotkey} disabled={!hotkeySupported}>
          {hotkeySaved ? "✓ Saved!" : "Save"}
        </button>
      </div>
    </div>
    {#if hotkeyError}
      <div style="padding: 6px 14px; font-size: 11px; color: var(--accent);">
        {hotkeyError}
      </div>
    {/if}
  </section>

  <section class="settings-group">
    <h3>{$_("settings.security")}</h3>

    {#if rootToast}
      <div
        class="root-toast"
        class:root-toast-warning={rootToastType === "warning"}
        class:root-toast-success={rootToastType === "success"}
        class:root-toast-quiet={rootToastType === "quiet"}
      >
        {rootToast}
      </div>
    {/if}

    {#if snapshotToast}
      <div class="root-toast root-toast-warning" class:root-toast-quiet={snapshotToast === NOT_CHANGED}>
        {snapshotToast}
      </div>
    {/if}

    {#if dryRunToast}
      <div
        class="root-toast"
        class:root-toast-success={$settings.security.dry_run}
        class:root-toast-warning={!$settings.security.dry_run}
        class:root-toast-quiet={dryRunToast === NOT_CHANGED}
      >
        {dryRunToast}
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.root_access")}</span>
        <span class="setting-desc">{$_("settings.root_access_desc")}</span>
        <span class="security-setting-status">
          {$settings.security.root_enabled
            ? rootRuntime
              ? rootRuntime.process_elevated
                ? "Policy enabled · Administrator/root detected"
                : "Policy enabled · OS elevation not detected"
              : "Policy enabled · privilege status unavailable"
            : "Policy disabled · root-tier actions blocked"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.security.root_enabled}
        onclick={toggleRoot}
        aria-label="Toggle Root Access"
        title="Toggle Root Access"
        aria-pressed={$settings.security.root_enabled}
        disabled={rootSaving || !rootRuntime}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    {#if $settings.security.root_enabled}
      <div class="root-status-banner">
        <span class="root-icon" aria-hidden="true"><ShieldAlert size={18} /></span>
        <div class="root-status-info">
          <span class="root-status-title">
            {rootRuntime
              ? rootRuntime.process_elevated
                ? "Root policy active · OS elevated"
                : "Root policy active · OS elevation not detected"
              : "Root policy active · privilege status unavailable"}
          </span>
          <span class="root-status-desc">
            {rootRuntime?.detail ||
              "Root-tier actions are allowed by Heliox policy; checking the daemon's OS privileges."}
          </span>
          {#if rootRuntime?.platform === "win32" && !rootRuntime.process_elevated}
            <span class="root-status-desc"> Windows will show a UAC prompt. Heliox stays running if you cancel. </span>
          {/if}
        </div>
        {#if rootRuntime?.platform === "win32" && !rootRuntime.process_elevated}
          <button class="elevation-button" onclick={requestAdministratorRestart} disabled={elevationRequesting}>
            {elevationRequesting ? "Waiting for UAC..." : "Restart as Administrator"}
          </button>
        {/if}
      </div>
    {/if}

    {#if elevationMessage}
      <div class="elevation-message">{elevationMessage}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.auto_snapshot")}</span>
        <span class="setting-desc">{$_("settings.auto_snapshot_desc")}</span>
        <span class="security-setting-status">
          {$settings.security.snapshot_on_destructive
            ? snapshotRuntime
              ? snapshotRuntime.ready
                ? `Protection ready · ${snapshotBackendLabel(snapshotRuntime.backend)}`
                : `Enabled but unavailable · ${snapshotBackendLabel(snapshotRuntime.backend)}`
              : "Enabled · backend status unavailable"
            : "Disabled · no automatic rollback point"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.security.snapshot_on_destructive}
        onclick={toggleAutoSnapshot}
        aria-label="Toggle Auto Snapshot"
        title="Toggle Auto Snapshot"
        aria-pressed={$settings.security.snapshot_on_destructive}
        disabled={snapshotSaving || !snapshotRuntime}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    {#if $settings.security.snapshot_on_destructive && snapshotRuntime && !snapshotRuntime.ready}
      <div class="snapshot-status-banner">
        <span class="root-icon" aria-hidden="true"><ShieldCheck size={18} /></span>
        <div class="root-status-info">
          <span class="snapshot-status-title">Snapshot protection is fail-closed</span>
          <span class="root-status-desc">{snapshotRuntime.detail}</span>
        </div>
        {#if rootRuntime?.platform === "win32" && !rootRuntime.process_elevated}
          <button
            class="elevation-button elevation-button-danger"
            onclick={requestAdministratorRestart}
            disabled={elevationRequesting}
          >
            {elevationRequesting ? "Waiting for UAC..." : "Fix: Restart as Administrator"}
          </button>
        {/if}
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.dry_run")}</span>
        <span class="setting-desc">{$_("settings.dry_run_desc")}</span>
        <span class="security-setting-status">
          {$settings.security.dry_run
            ? "Active · every planned action is simulation-only"
            : "Inactive · approved actions execute normally"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.security.dry_run}
        onclick={toggleDryRun}
        aria-label="Toggle Dry Run Mode"
        title="Toggle Dry Run Mode"
        aria-pressed={$settings.security.dry_run}
        disabled={dryRunSaving}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    {#if $settings.security.dry_run}
      <div class="dry-run-status-banner">
        <span class="root-icon">🧪</span>
        <div class="root-status-info">
          <span class="dry-run-status-title">Dry Run is active</span>
          <span class="root-status-desc">
            Plans are validated, simulated, and written to the audit trail. Action handlers are not called.
          </span>
        </div>
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.snapshot_retention")}</span>
        <span class="setting-desc">{$_("settings.snapshot_retention_desc")}</span>
        {#if snapshotRuntime}
          <span class="security-setting-status">{snapshotRuntime.retention_detail}</span>
        {/if}
      </div>
      <input
        type="number"
        class="input-sm"
        value={$settings.security.snapshot_retention_count}
        onchange={updateRetention}
        min="1"
        max="100"
        disabled={!snapshotRuntime?.retention_supported}
        title={snapshotRuntime?.retention_detail || "Checking snapshot backend"}
      />
    </div>
    <AskWhenUnsure />
  </section>

  <section class="settings-group">
    <h3>{$_("settings.usage")}</h3>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.total_tokens")}</span>
        <span class="setting-desc">{$_("settings.total_tokens_desc")}</span>
      </div>
      <span>{$session.totalTokens}</span>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.estimated_cost")}</span>
        <span class="setting-desc">{$_("settings.estimated_cost_desc")}</span>
      </div>
      <span>
        {$settings.model.provider === "ollama"
          ? $_("settings.free_local")
          : $settings.model.provider === "subscription"
            ? "Included plan quota"
            : `$${$session.estimatedCost.toFixed(4)}`}
      </span>
    </div>

    <div class="setting-row">
      <button class="btn-save" onclick={() => session.resetUsage()}>{$_("settings.reset_usage")}</button>
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.screen_vision")}</h3>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.capture_interval")}</span>
        <span class="setting-desc">{$_("settings.capture_interval_desc")}</span>
      </div>
      <input
        type="number"
        class="input-sm"
        value={$settings.screen_vision?.capture_interval_seconds ?? 3}
        onchange={updateScreenVisionInterval}
        min="0.5"
        max="60"
        step="0.5"
      />
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.camera_intelligence")}</h3>
    <p class="gesture-cursor-warning">{$_("settings.camera_intelligence_desc")}</p>

    {#if visionToast}
      <div class="root-toast root-toast-warning">{visionToast}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.enhanced_3d_hand_tracking")}</span>
        <span class="setting-desc">{$_("settings.enhanced_3d_hand_tracking_desc")}</span>
        <span class="security-setting-status">
          {$settings.vision?.mediapipe_backend === "tasks"
            ? $_("settings.enhanced_3d_status_on")
            : $settings.vision?.gaze_tracking_enabled
              ? $_("settings.enhanced_3d_status_forced")
              : $_("settings.enhanced_3d_status_off")}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.vision?.mediapipe_backend === "tasks"}
        onclick={toggleEnhanced3DHandTracking}
        aria-label="Toggle Enhanced 3D Hand Tracking"
        title="Toggle Enhanced 3D Hand Tracking"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <h4 class="settings-subheading">{$_("settings.gaze_tracking")}</h4>
    <p class="setting-section-note">{$_("settings.gaze_tracking_desc")}</p>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.gaze_tracking_enabled")}</span>
        <span class="setting-desc">{$_("settings.gaze_tracking_enabled_desc")}</span>
      </div>
      <button
        class="toggle"
        class:active={$settings.vision?.gaze_tracking_enabled}
        onclick={toggleGazeTracking}
        aria-label="Toggle Gaze Tracking"
        title="Toggle Gaze Tracking"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div
      class="gaze-status-row"
      class:active={$settings.vision?.gaze_tracking_enabled && $gazeRuntime.phase === "active"}
      class:error={$settings.vision?.gaze_tracking_enabled &&
        ($gazeRuntime.phase === "error" || $gazeRuntime.daemonStatus === "error")}
    >
      <span class="gaze-status-dot"></span>
      <div class="gaze-status-copy">
        <strong>
          {#if !$settings.vision?.gaze_tracking_enabled}
            {$_("settings.gaze_status_off")}
          {:else if $gazeRuntime.phase === "loading"}
            {$_("settings.gaze_status_loading")}
          {:else if $gazeRuntime.phase === "scanning"}
            {$_("settings.gaze_status_scanning")}
          {:else if $gazeRuntime.phase === "stabilizing"}
            Gaze stabilizing
          {:else if $gazeRuntime.phase === "active" && $gazeRuntime.region}
            {$_("settings.gaze_status_active")}: {$gazeRuntime.region}
            ({Math.round(($gazeRuntime.confidence ?? 0) * 100)}%)
          {:else if $gazeRuntime.phase === "error"}
            {$_("settings.gaze_status_error")}
          {:else}
            {$_("settings.gaze_status_ready")}
          {/if}
        </strong>
        <span>
          {#if $settings.vision?.gaze_tracking_enabled && $gazeRuntime.message}
            {$gazeRuntime.message}
          {:else if $settings.vision?.gaze_tracking_enabled}
            {$_("settings.gaze_status_ready_desc")}
          {:else}
            {$_("settings.gaze_status_off_desc")}
          {/if}
        </span>
      </div>
      {#if $settings.vision?.gaze_tracking_enabled && !$gazeRuntime.cameraActive}
        <button class="gaze-open-command" onclick={onOpenCommand}>
          {$_("settings.gaze_open_command")}
        </button>
      {/if}
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.preview")}</h3>
    <p class="gesture-cursor-warning">{$_("settings.preview_desc")}</p>

    {#if previewToast}
      <div
        class="root-toast"
        class:root-toast-success={$settings.preview?.enabled}
        class:root-toast-warning={!$settings.preview?.enabled}
        class:root-toast-quiet={previewToast === NOT_CHANGED}
      >
        {previewToast}
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.preview_enabled")}</span>
        <span class="setting-desc">{$_("settings.preview_enabled_desc")}</span>
        <span class="security-setting-status">
          {$settings.preview?.enabled
            ? "Active · autonomous actions fail closed if a real preview is unavailable"
            : "Inactive · no pre-action preview gate"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.preview?.enabled}
        onclick={togglePreview}
        aria-label="Toggle simulate-before-executing preview"
        title="Toggle simulate-before-executing preview"
        disabled={previewSaving}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>
  </section>

  <section class="settings-group" data-testid="undo-settings">
    <h3>{$_("settings.undo")}</h3>
    <p class="setting-section-note">{$_("settings.undo_desc")}</p>

    {#if undoToast}
      <div class="root-toast root-toast-success">{undoToast}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.undo_enabled")}</span>
        <span class="setting-desc">
          {$_("settings.undo_enabled_desc", { values: { days: $settings.undo?.retention_days ?? 7 } })}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.undo?.enabled}
        onclick={toggleUndo}
        aria-label={$_("settings.undo_enabled")}
        title={$_("settings.undo_enabled")}
        disabled={undoSaving}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.undo_clear")}</span>
        <span class="setting-desc">{$_("settings.undo_clear_desc")}</span>
      </div>
      <button class="btn-save" onclick={clearUndoHistory} disabled={undoSaving}>
        {$_("settings.undo_clear_button")}
      </button>
    </div>
  </section>

  <section class="settings-group">
    <h3>Typed decision model · research</h3>
    <p class="setting-section-note">
      Optional local MCP scoring for dynamic yes/no, choice, or ordered options. Disabled by default; scores never
      approve actions or enter the Heliox planner. Candidate probabilities are assigned by the model, not validated
      probabilities of correctness; choice/score confidence is distribution concentration. Inputs are not saved or
      uploaded.
    </p>
    {#if typedDecisionToast}
      <div class="root-toast" role="status">{typedDecisionToast}</div>
    {/if}
    <label class="typed-decision-field">
      <span class="setting-label">Local artifact directory</span>
      <input
        class="input-md"
        type="text"
        bind:value={typedDecisionPaths.artifact_dir}
        autocomplete="off"
        spellcheck="false"
        placeholder="Absolute path containing adapter/ and head.npz"
        aria-label="Local typed decision model artifact directory"
        disabled={typedDecisionSaving}
      />
    </label>
    <label class="typed-decision-field">
      <span class="setting-label">Research report file</span>
      <input
        class="input-md"
        type="text"
        bind:value={typedDecisionPaths.report_path}
        autocomplete="off"
        spellcheck="false"
        placeholder="Absolute path to the model report JSON"
        aria-label="Local typed decision model report path"
        disabled={typedDecisionSaving}
      />
    </label>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Research-only MCP scoring</span>
        <span class="setting-desc">
          {$settings.typed_decision?.enabled
            ? "Enabled · weights load on demand and are released when disabled"
            : "Disabled · no model files are loaded or downloaded"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.typed_decision?.enabled}
        onclick={toggleTypedDecision}
        aria-label="Toggle research-only typed decision scoring"
        title="Toggle research-only typed decision scoring"
        disabled={typedDecisionSaving}
      >
        <span class="toggle-knob"></span>
      </button>
    </div>
    <div class="setting-row">
      <span class="setting-desc">The MCP tool supports at most 64 options per request.</span>
      <button class="typed-decision-save" onclick={saveTypedDecisionPaths} disabled={typedDecisionSaving}>
        Save paths
      </button>
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.gesture_cursor")}</h3>

    <p class="gesture-cursor-warning">{$_("settings.gesture_cursor_warning")}</p>

    {#if gestureCursorToast}
      <div class="root-toast root-toast-warning">{gestureCursorToast}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.gesture_cursor_enabled")}</span>
        <span class="setting-desc">{$_("settings.gesture_cursor_enabled_desc")}</span>
        <span class="security-setting-status">
          {$settings.gesture_cursor?.enabled
            ? "Enabled · cursor movement still requires the visible Cursor Mode button"
            : "Disabled · camera gestures cannot move or click the OS cursor"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.gesture_cursor?.enabled}
        onclick={toggleGestureCursor}
        aria-label="Toggle Gesture Cursor Control"
        title="Toggle Gesture Cursor Control"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    {#if $settings.gesture_cursor?.enabled}
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.gesture_cursor_sensitivity")}</span>
          <span class="setting-desc">{$_("settings.gesture_cursor_sensitivity_desc")}</span>
        </div>
        <input
          type="number"
          class="input-sm"
          value={$settings.gesture_cursor?.sensitivity ?? 1.0}
          onchange={updateGestureCursorSensitivity}
          min="0.1"
          max="3"
          step="0.1"
        />
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.gesture_cursor_blend")}</span>
          <span class="setting-desc">{$_("settings.gesture_cursor_blend_desc")}</span>
        </div>
        <input
          type="number"
          class="input-sm"
          value={$settings.gesture_cursor?.blend ?? 0.3}
          onchange={updateGestureCursorBlend}
          min="0"
          max="1"
          step="0.05"
        />
      </div>
    {/if}
  </section>

  <section class="settings-group">
    <h3>{$_("settings.gesture_calibration")}</h3>
    <p class="gesture-cursor-warning">{$_("settings.gesture_calibration_desc")}</p>

    {#if gestureCalibrationToast}
      <div class="root-toast root-toast-success">{gestureCalibrationToast}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.gesture_calibration_enabled")}</span>
        <span class="setting-desc">{$_("settings.gesture_calibration_enabled_desc")}</span>
        <span class="security-setting-status">
          {$settings.adaptive_calibration?.gesture_enabled
            ? "Learning active · bounded thresholds update after confirmed samples"
            : "Paused · shipped thresholds are used without learning"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.adaptive_calibration?.gesture_enabled}
        onclick={toggleGestureCalibration}
        aria-label="Toggle Adaptive Gesture Calibration"
        title="Toggle Adaptive Gesture Calibration"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.gesture_calibration_learned")}</span>
        <span class="setting-desc">
          {#if gestureCalibrationSnapshot.pinchSampleCount === 0 && gestureCalibrationSnapshot.thumbSampleCount === 0}
            {$_("settings.gesture_calibration_no_data")}
          {:else}
            {$_("settings.gesture_calibration_pinch_samples")}: {gestureCalibrationSnapshot.pinchSampleCount} · {$_(
              "settings.gesture_calibration_thumb_samples",
            )}: {gestureCalibrationSnapshot.thumbSampleCount}
          {/if}
        </span>
      </div>
      <button class="btn-save" onclick={resetGestureCalibration}>{$_("settings.gesture_calibration_reset")}</button>
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.voice_calibration")}</h3>
    <p class="gesture-cursor-warning">{$_("settings.voice_calibration_desc")}</p>

    {#if voiceCalibrationToast}
      <div class="root-toast root-toast-success">{voiceCalibrationToast}</div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.voice_calibration_enabled")}</span>
        <span class="setting-desc">{$_("settings.voice_calibration_enabled_desc")}</span>
        <span class="security-setting-status">
          {$settings.adaptive_calibration?.voice_wake_word_enabled
            ? "Active · the daemon's Hey Heliox listener can use promoted variants"
            : "Inactive · only exact built-in wake words are accepted"}
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.adaptive_calibration?.voice_wake_word_enabled}
        onclick={toggleVoiceCalibration}
        aria-label="Toggle Adaptive Wake-Word Matching"
        title="Toggle Adaptive Wake-Word Matching"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.voice_calibration_learned")}</span>
        <span class="setting-desc">
          {#if !voiceVariantsAvailable}
            Calibration status unavailable
          {:else if voiceVariants.length === 0}
            {$_("settings.voice_calibration_no_data")}
          {:else}
            {#each voiceVariants as variant}
              "{variant.text}" ({variant.confirmed_count}/{voicePromotionThreshold}){#if variant !== voiceVariants[voiceVariants.length - 1]},
              {/if}
            {/each}
          {/if}
        </span>
      </div>
      <button class="btn-save" onclick={resetVoiceCalibration} disabled={!voiceVariantsAvailable}>
        {$_("settings.voice_calibration_reset")}
      </button>
    </div>
    <WakeTeach />
    <FollowUpCounts />
    <Acknowledge />
    <Disagree />
  </section>

  <section class="settings-group">
    <h3>{$_("settings.voice_speech")}</h3>
    <p class="gesture-cursor-warning">{$_("settings.voice_speech_desc")}</p>

    {#if speechToast}
      <div
        class="root-toast"
        class:root-toast-success={!speechToast.includes("not changed") && !speechToast.includes("failed")}
        class:root-toast-warning={speechToast.includes("not changed") || speechToast.includes("failed")}
      >
        {speechToast}
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Microphone Input</span>
        <span class="setting-desc">Audio device used by Heliox Active and local wake-word recognition.</span>
        {#if audioInputMessage}
          <span class="security-setting-status">{audioInputMessage}</span>
        {/if}
      </div>
      <select
        class="input-md"
        value={$settings.voice?.input_device ?? "auto"}
        onchange={updateAudioInput}
        disabled={speechSaving ||
          (audioInputDevices.length === 0 && ($settings.voice?.input_device ?? "auto") === "auto")}
      >
        <option value="auto">Automatic (system default)</option>
        {#if ($settings.voice?.input_device ?? "auto") !== "auto" && !audioInputDevices.some((device) => device.id === $settings.voice?.input_device)}
          <option value={$settings.voice?.input_device}>Saved device (not connected)</option>
        {/if}
        {#each audioInputDevices as device}
          <option value={device.id}>
            {device.name} — {device.hostapi}{device.is_default ? " (system default)" : ""}
          </option>
        {/each}
      </select>
    </div>

    {#each Object.entries($settings.voice?.headset_input_choices ?? {}) as [headset, input] (headset)}
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">With {headset}</span>
          <span class="setting-desc">
            Heliox listens with {input.split("::").pop()}, because this headset sends call-quality sound. It still
            speaks through the headset.
          </span>
        </div>
        <button
          type="button"
          class="btn-secondary"
          onclick={(event) => {
            const { [headset]: _removed, ...rest } = $settings.voice?.headset_input_choices ?? {};
            void saveSetting("voice", { headset_input_choices: rest }, { event });
          }}
        >
          Use the headset microphone again
        </button>
      </div>
    {/each}

    <SpeechModels />

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Speech recognition engine</span>
        <span class="setting-desc">
          Automatic prefers faster local recognition and falls back safely when unavailable.
        </span>
      </div>
      <select
        class="input-md"
        name="transcription_engine"
        value={$settings.voice?.transcription_engine ?? "auto"}
        onchange={updateSpeechRecognition}
        disabled={speechSaving}
      >
        <option value="auto">Automatic (recommended)</option>
        <option value="faster_whisper">Faster-Whisper only</option>
        <option value="openai_whisper">OpenAI Whisper only</option>
        <option value="streaming">Streaming (English, fastest, live captions)</option>
      </select>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">End of turn</span>
        <span class="setting-desc">
          Smart listens to how your sentence ends: it answers as soon as you finish and waits while you pause to think.
          Silence only waits out a fixed pause.
        </span>
      </div>
      <select
        class="input-md"
        name="turn_detection"
        value={$settings.voice?.turn_detection ?? "smart_turn"}
        onchange={updateSpeechRecognition}
        disabled={speechSaving}
      >
        <option value="smart_turn">Smart (recommended)</option>
        <option value="silence">Silence only</option>
      </select>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Recognition quality</span>
        <span class="setting-desc">
          Small is the recommended accuracy/speed balance; larger models need more memory.
        </span>
      </div>
      <select
        class="input-md"
        name="whisper_model"
        value={$settings.voice?.whisper_model ?? "base"}
        onchange={updateSpeechRecognition}
        disabled={speechSaving}
      >
        <option value="tiny">Fastest (tiny)</option>
        <option value="base">Fast (base)</option>
        <option value="small">Balanced (small, recommended)</option>
        <option value="medium">More accurate (medium)</option>
        <option value="turbo">Most accurate fast model (turbo)</option>
      </select>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Recognition language</span>
        <span class="setting-desc">
          Automatic supports multilingual speech; selecting a language can improve speed and accuracy. "Hey Heliox" and
          the microphone button work in every language. Replies without the wake phrase are read in English; in another
          language Heliox takes a short answer right after its own question, otherwise say "Hey Heliox" again.
        </span>
      </div>
      <select
        class="input-md"
        name="language"
        value={$settings.voice?.language ?? "auto"}
        onchange={updateSpeechRecognition}
        disabled={speechSaving}
      >
        <option value="auto">Automatic language detection</option>
        <option value="en">English</option>
        <option value="hi">Hindi</option>
        <option value="es">Spanish</option>
        <option value="fr">French</option>
        <option value="de">German</option>
        <option value="it">Italian</option>
        <option value="ja">Japanese</option>
        <option value="ko">Korean</option>
        <option value="pt">Portuguese</option>
        <option value="zh">Chinese</option>
      </select>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Test speech recognition</span>
        <span class="setting-desc">Shows exactly what Heliox hears without executing the phrase.</span>
      </div>
      <button class="btn-save" onclick={testSpeechRecognition} disabled={speechSaving || recognitionTesting}>
        {recognitionTesting ? "Listening…" : "Test microphone"}
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Speak aloud</span>
        <span class="setting-desc">
          Heliox says its replies, approval reasons, warnings, suggestions and reminders out loud, and with the
          companion on, each step. Off: everything stays on screen as text, and the local voice is not loaded.
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.voice?.speak_aloud ?? true}
        onclick={toggleSpeakAloud}
        disabled={speechSaving || speechTesting}
        role="switch"
        aria-checked={$settings.voice?.speak_aloud ?? true}
        aria-label="Speak aloud"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.tts_engine")}</span>
        <span class="setting-desc">{$_("settings.tts_engine_desc")}</span>
        <span class="security-setting-status">Used by voice replies, live narration, supervision, and this test.</span>
      </div>
      <select
        class="input-md"
        value={$settings.voice?.tts_engine ?? "kokoro_tts"}
        onchange={updateTtsEngine}
        disabled={speechSaving || speechTesting}
      >
        <option value="kokoro_tts">Kokoro TTS (Natural)</option>
        <option value="pocket_tts">Pocket TTS</option>
        <option value="os_native">OS Voice</option>
      </select>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.tts_voice")}</span>
        <span class="setting-desc">{$_("settings.tts_voice_desc")}</span>
      </div>
      <select
        class="input-md"
        value={$settings.voice?.tts_voice ?? "af_heart"}
        onchange={updateTtsVoice}
        disabled={$settings.voice?.tts_engine === "os_native" || speechSaving || speechTesting}
      >
        {#each $settings.voice?.tts_engine === "kokoro_tts" ? kokoroTtsVoices : pocketTtsVoices as voiceOption}
          <option value={voiceOption}>{voiceOption}</option>
        {/each}
      </select>
    </div>

    {#if onWindows}
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">Sound output</span>
          <span class="setting-desc">
            How Heliox's own voices reach your speakers. Automatic uses WASAPI, which starts sooner, and changes to
            Classic on a device where WASAPI fails. Choose Classic if the voice crackles or cuts out.
          </span>
        </div>
        <select
          class="input-md"
          aria-label="Sound output"
          value={$settings.voice?.output_interface ?? "auto"}
          onchange={updateOutputInterface}
          disabled={$settings.voice?.tts_engine === "os_native" || speechSaving || speechTesting}
        >
          <option value="auto">Automatic</option>
          <option value="wasapi">WASAPI</option>
          <option value="classic">Classic (MME)</option>
        </select>
      </div>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Use the system voice on computers with little memory</span>
        <span class="setting-desc">
          Heliox's own voice needs about 2 GB of memory. On a computer with less than 10 GB in all, Heliox speaks with
          the system voice instead, so your other programs keep their room.
        </span>
      </div>
      <button
        class="toggle"
        class:active={$settings.voice?.light_on_small_memory ?? true}
        onclick={toggleLightOnSmallMemory}
        disabled={speechSaving || speechTesting}
        role="switch"
        aria-checked={$settings.voice?.light_on_small_memory ?? true}
        aria-label="Use the system voice on computers with little memory"
      >
        <span class="toggle-knob"></span>
      </button>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Test configured voice</span>
        <span class="setting-desc">
          Speaks one short sentence through the selected engine and voice. It plays with Speak aloud off too, and may
          load the voice to do it.
        </span>
      </div>
      {#if speechTesting}
        <button class="btn-save" onclick={stopConfiguredVoice}>Stop test</button>
      {:else}
        <button class="btn-save" onclick={testConfiguredVoice} disabled={speechSaving}>Test voice</button>
      {/if}
    </div>

    <SpeechDriverErrorsRow />
    <LocalVoices />
    <RecogniserStoppedRow />
  </section>

  <section class="settings-group">
    <h3>{$_("settings.model")}</h3>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.provider")}</span>
        <span class="setting-desc">{$_("settings.provider_desc")}</span>
      </div>
      <div class="btn-group">
        <button
          class:active={$settings.model.provider === "ollama" || $settings.model.provider === "local"}
          onclick={() => setProvider("ollama")}
        >
          Ollama
        </button>
        <button class:active={$settings.model.provider === "cloud"} onclick={() => setProvider("cloud")}>Cloud</button>
        <button
          class:active={$settings.model.provider === "subscription"}
          onclick={() => setProvider("subscription")}
          title="Use the signed-in Codex or Claude CLI chosen under Existing AI subscription"
        >
          Subscription
        </button>
      </div>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.reasoning_mode")}</span>
        <span class="setting-desc">{$_("settings.reasoning_mode_desc")}</span>
      </div>
      <div class="btn-group">
        <button class:active={$settings.model.mode === "lightweight"} onclick={() => setMode("lightweight")}>
          {$_("settings.light")}
        </button>
        <button class:active={$settings.model.mode === "full"} onclick={() => setMode("full")}>
          {$_("settings.full")}
        </button>
      </div>
    </div>

    {#if $settings.model.provider === "ollama"}
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.ollama_model")}</span>
          <span class="setting-desc">{$_("settings.ollama_model_desc")}</span>
        </div>
        {#if availableOllamaModels.length > 0}
          <select class="input-md" value={$settings.model.ollama_model} onchange={updateOllamaModel}>
            {#each availableOllamaModels as modelOption}
              <option value={modelOption}>{modelOption}</option>
            {/each}
          </select>
        {:else}
          <input
            type="text"
            class="input-md"
            value={$settings.model.ollama_model}
            onchange={updateOllamaModel}
            placeholder="llama3.1:8b"
          />
        {/if}
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.gpu_memory")}</span>
          <span class="setting-desc">{$_("settings.gpu_memory_desc")}</span>
        </div>
        <input
          type="number"
          class="input-sm"
          value={$settings.model.gpu_memory_limit_mb}
          onchange={updateGpuLimit}
          min="0"
          step="512"
        />
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">Idle model unload</span>
          <span class="setting-desc">
            Seconds to keep a local model in memory after its last request; 0 unloads immediately.
          </span>
        </div>
        <input
          type="number"
          class="input-sm"
          value={$settings.model.idle_unload_seconds}
          onchange={(event) =>
            saveSetting(
              "model",
              {
                idle_unload_seconds: Number.parseInt((event.target as HTMLInputElement).value, 10) || 0,
              },
              { event },
            )}
          min="0"
          max="86400"
          step="30"
        />
      </div>
    {/if}

    {#if ($settings.model.provider === "ollama" || $settings.model.provider === "local") && $settings.model_elsewhere}
      <div class="setting-row" data-testid="model-elsewhere">
        <div class="setting-info">
          <span class="setting-label">Where the model runs</span>
          <span class="setting-desc">
            This model runs on another computer: what Heliox sends to it follows the sharing settings for models that
            are not on this computer. Change them under Cloud API, Your profile and the model.
          </span>
          <span class="security-setting-status">At {$settings.model_elsewhere}, set in config.toml</span>
        </div>
      </div>
    {/if}
  </section>

  <section class="settings-group">
    <h3>{$_("settings.cloud_api")}</h3>
    <ProfileSharing />

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.cloud_provider")}</span>
        <span class="setting-desc">{$_("settings.cloud_provider_desc")}</span>
      </div>
      <div class="btn-group">
        <button class:active={$settings.model.cloud_provider === "gemini"} onclick={() => setCloudProvider("gemini")}>
          Gemini
        </button>
        <button class:active={$settings.model.cloud_provider === "openai"} onclick={() => setCloudProvider("openai")}>
          OpenAI
        </button>
        <button
          class:active={$settings.model.cloud_provider === "openrouter"}
          onclick={() => setCloudProvider("openrouter")}
        >
          OpenRouter
        </button>
        <button class:active={$settings.model.cloud_provider === "claude"} onclick={() => setCloudProvider("claude")}>
          Claude
        </button>
        <button class:active={$settings.model.cloud_provider === "meta"} onclick={() => setCloudProvider("meta")}>
          Meta
        </button>
      </div>
    </div>

    <PlannerModel />

    <TalkModel />

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.api_key")}</span>
        <span class="setting-desc">{$_("settings.api_key_desc")}</span>
      </div>
      <div class="api-key-field">
        <div class="api-key-row">
          <input
            type="password"
            class="input-md"
            bind:value={apiKeyInput}
            placeholder={$settings.model.cloud_provider === "openrouter"
              ? "sk-or-v1-..."
              : $_("settings.api_key_placeholder")}
          />
          <button class="btn-save" onclick={saveApiKey} disabled={apiKeySaving}>
            {apiKeySaved ? $_("settings.saved") : apiKeySaving ? $_("settings.saving") : $_("settings.save")}
          </button>
        </div>
        {#if $settings.model.cloud_provider}
          <p class="api-key-status">
            {storedApiKeyProviders.includes($settings.model.cloud_provider)
              ? `A ${$settings.model.cloud_provider} key is saved in the OS credential store.`
              : `No ${$settings.model.cloud_provider} key is saved yet.`}
          </p>
        {/if}
        {#if apiKeyError}
          <p class="api-key-error" role="alert">{apiKeyError}</p>
        {/if}
      </div>
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.restrictions")}</h3>

    {#each restrictionFields as field}
      <div class="restriction-editor">
        <span class="setting-label">{$_(field.labelKey)}</span>
        <div class="restriction-chips">
          {#each $settings.restrictions?.[field.key] ?? [] as entry}
            <span class="restriction-chip">
              <code>{entry}</code>
              <button
                class="chip-remove"
                title="Remove"
                disabled={restrictionSaving}
                onclick={() => removeRestrictionEntry(field.key, entry)}
              >
                &times;
              </button>
            </span>
          {:else}
            <span class="restriction-empty">{$_("settings.configured")}: 0</span>
          {/each}
        </div>
        <div class="restriction-add-row">
          <input
            type="text"
            class="input-md"
            placeholder={field.placeholder}
            bind:value={newRestrictionEntry[field.key]}
            onkeydown={(e) => {
              if (e.key === "Enter") addRestrictionEntry(field.key);
            }}
          />
          <button class="btn-save" disabled={restrictionSaving} onclick={() => addRestrictionEntry(field.key)}>
            Add
          </button>
        </div>
      </div>
    {/each}
  </section>

  <section class="settings-group subscription-panel">
    <h3>Existing AI subscription</h3>
    <div class="subscription-notice">
      Heliox invokes the official local CLI in a tool-free, read-only planning sandbox. Codex or Claude owns the login;
      Heliox never reads browser cookies, OAuth tokens, or API keys.
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Subscription provider</span>
        <span class="setting-desc">Use a ChatGPT Codex or Claude Code subscription already signed in on this PC.</span>
      </div>
      <div class="btn-group">
        <button
          class:active={$settings.model.subscription_provider === "codex"}
          onclick={() => setSubscriptionProvider("codex")}
        >
          Codex
        </button>
        <button
          class:active={$settings.model.subscription_provider === "claude"}
          onclick={() => setSubscriptionProvider("claude")}
        >
          Claude Code
        </button>
      </div>
    </div>

    <div class="setting-row">
      <div class="setting-info subscription-status-copy">
        <span class="setting-label">Connection</span>
        {#if subscriptionStatusLoading}
          <span class="setting-desc">Checking the official CLI...</span>
        {:else if subscriptionStatus}
          <span
            class:status-ok={subscriptionStatus.subscription}
            class:status-warning={!subscriptionStatus.subscription}
          >
            {subscriptionStatus.subscription ? "Subscription connected" : "Not connected"}
            {subscriptionStatus.version ? ` · ${subscriptionStatus.version}` : ""}
          </span>
          <span class="setting-desc">{subscriptionStatus.message}</span>
        {:else}
          <span class="setting-desc">Status has not been checked.</span>
        {/if}
      </div>
      <div class="subscription-actions">
        <button class="btn-save" onclick={startSubscriptionLogin} disabled={subscriptionStatusLoading}>
          {subscriptionStatus?.authenticated ? "Reconnect" : "Connect"}
        </button>
        <button
          class="btn-secondary"
          onclick={() => refreshSubscriptionStatus($settings.model.subscription_provider, true)}
          disabled={subscriptionStatusLoading}
        >
          Refresh
        </button>
      </div>
    </div>
    {#if subscriptionActionMessage}
      <p class="subscription-message" role="status">{subscriptionActionMessage}</p>
    {/if}

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Model</span>
        <span class="setting-desc">Leave blank for the CLI default, or enter any model supported by your plan.</span>
      </div>
      <input
        type="text"
        class="input-md subscription-model-input"
        value={$settings.model.subscription_model}
        onchange={updateSubscriptionModel}
        placeholder={$settings.model.subscription_provider === "codex" ? "Default Codex model" : "Default Claude model"}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Planning timeout</span>
        <span class="setting-desc">Stops a stalled CLI request; allowed range is 15–600 seconds.</span>
      </div>
      <input
        type="number"
        class="input-sm"
        value={$settings.model.subscription_timeout_seconds}
        onchange={updateSubscriptionTimeout}
        min="15"
        max="600"
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Prompt context cap</span>
        <span class="setting-desc">
          Limits Heliox context before each request. Lower values reduce usage; 48,000 characters is the balanced
          default.
        </span>
      </div>
      <input
        type="number"
        class="input-sm"
        value={$settings.model.subscription_max_prompt_chars}
        onchange={updateSubscriptionPromptCap}
        min="16000"
        max="200000"
        step="1000"
      />
    </div>

    {#if subscriptionStatus?.last_usage && Object.keys(subscriptionStatus.last_usage).length > 0}
      <div class="usage-strip">
        Last call: {subscriptionStatus.last_usage.input_tokens ?? 0} provider input · {subscriptionStatus.last_usage
          .uncached_input_tokens ??
          subscriptionStatus.last_usage.input_tokens ??
          0}
        uncached · {subscriptionStatus.last_usage.cached_input_tokens ?? 0} cached · {subscriptionStatus.last_usage
          .output_tokens ?? 0} output. Heliox supplied about {subscriptionStatus.last_usage
          .heliox_estimated_prompt_tokens ?? 0} prompt tokens.
      </div>
    {/if}
    {#if subscriptionStatus?.session_usage && Object.keys(subscriptionStatus.session_usage).length > 0}
      <div class="usage-strip">
        This Heliox session: {subscriptionStatus.session_usage.input_tokens ?? 0} provider input · {subscriptionStatus
          .session_usage.cached_input_tokens ?? 0} cached · {subscriptionStatus.session_usage.output_tokens ?? 0} output tokens.
      </div>
    {/if}
  </section>

  <section class="settings-group audit-log-section">
    <LazyPanel load={() => import("./PermissionAuditLog.svelte")} />
  </section>

  <section class="settings-group audit-log-section">
    <LazyPanel load={() => import("./GatewayPolicyEditor.svelte")} />
  </section>

  <section class="settings-group audit-log-section">
    <LazyPanel load={() => import("./GatewayAuditLog.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./RiskWorldModelPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./BrainSection.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./TemporalMemoryPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./OnlineLearningPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./coadaptation/CoAdaptationPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./StrategyEvolutionPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./EvolutionHarnessPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./AgentMeshPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./GestureWorkflowBindings.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./VoiceGestureWorkflowStatus.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./RecordedWorkflowsPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./SelfHealingPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./NarrationPanel.svelte")} />
  </section>

  <section class="settings-group feature-panel-section">
    <LazyPanel load={() => import("./SupervisionPanel.svelte")} />
  </section>

  <section class="settings-group">
    <h3>Data & Export</h3>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Export Chat History</span>
        <span class="setting-desc">Save the current session history and tool logs to your Downloads folder.</span>
      </div>
      <div class="btn-group">
        <button onclick={() => session.exportChat("markdown")}>Markdown</button>
        <button onclick={() => session.exportChat("json")}>JSON</button>
      </div>
    </div>
  </section>

  <section class="settings-group">
    <h3>Budget &amp; Limits</h3>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Request rate limit</span>
        <span class="setting-desc">
          Throttle LLM calls across providers to prevent bursts and accidental quota exhaustion.
        </span>
      </div>
      <div class="btn-group">
        <button
          class:active={$settings.model.rate_limit_enabled}
          onclick={() => saveSetting("model", { rate_limit_enabled: true })}
        >
          On
        </button>
        <button
          class:active={!$settings.model.rate_limit_enabled}
          onclick={() => saveSetting("model", { rate_limit_enabled: false })}
        >
          Off
        </button>
      </div>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Sustained requests per minute</span>
        <span class="setting-desc">Continuous request rate after the initial burst is consumed.</span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="1"
        max="10000"
        step="1"
        value={$settings.model.rate_limit_rpm}
        onchange={(event) =>
          saveSetting(
            "model",
            {
              rate_limit_rpm: Number.parseInt((event.target as HTMLInputElement).value, 10) || 1,
            },
            { event },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Request burst capacity</span>
        <span class="setting-desc">Maximum immediate calls before sustained throttling begins.</span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="1"
        max="1000"
        step="1"
        value={$settings.model.rate_limit_burst}
        onchange={(event) =>
          saveSetting(
            "model",
            {
              rate_limit_burst: Number.parseInt((event.target as HTMLInputElement).value, 10) || 1,
            },
            { event },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Budget enforcement</span>
        <span class="setting-desc">
          Master switch for all budget checks. When off, none of the limits below are enforced.
        </span>
      </div>
      <div class="btn-group">
        <button
          class:active={$settings.model.budget_enabled}
          onclick={() => saveSetting("model", { budget_enabled: true })}
        >
          On
        </button>
        <button
          class:active={!$settings.model.budget_enabled}
          onclick={() => saveSetting("model", { budget_enabled: false })}
        >
          Off
        </button>
      </div>
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Monthly USD limit</span>
        <span class="setting-desc">Cumulative cap across all cloud calls for the current calendar month.</span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="0"
        step="0.5"
        value={$settings.model.budget_monthly_limit_usd}
        onchange={(e) =>
          saveSetting(
            "model",
            {
              budget_monthly_limit_usd: parseFloat((e.target as HTMLInputElement).value) || 0,
            },
            { event: e },
          )}
      />
    </div>

    <BudgetSpent />

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Per-action token cap</span>
        <span class="setting-desc">
          Maximum estimated input tokens for a single LLM call. Oversized prompts are blocked before being sent.
        </span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="0"
        step="500"
        value={$settings.model.max_tokens_per_action}
        onchange={(e) =>
          saveSetting(
            "model",
            {
              max_tokens_per_action: parseInt((e.target as HTMLInputElement).value, 10) || 0,
            },
            { event: e },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Per-task token cap</span>
        <span class="setting-desc">
          Cumulative token budget for a single user task. Halts the task cleanly when exceeded.
        </span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="0"
        step="5000"
        value={$settings.model.max_tokens_per_task}
        onchange={(e) =>
          saveSetting(
            "model",
            {
              max_tokens_per_task: parseInt((e.target as HTMLInputElement).value, 10) || 0,
            },
            { event: e },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Per-task USD cap</span>
        <span class="setting-desc">
          Cumulative USD cap per task. Useful for bounding cloud spend on autonomous loops.
        </span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="0"
        step="0.01"
        value={$settings.model.max_usd_per_task}
        onchange={(e) =>
          saveSetting(
            "model",
            { max_usd_per_task: parseFloat((e.target as HTMLInputElement).value) || 0 },
            { event: e },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <label class="setting-label" for="default-task-cap">Ask before a task costs more than (USD)</label>
        <span class="setting-desc">
          At this amount a task pauses before its next model call and asks you to set a new limit or stop. A background
          job stops and says so. 0 turns it off. You can change it for one task on its plan. The per-task cap above
          still stops a task's steps on its own, unless you set a limit on that task.
        </span>
      </div>
      <input
        id="default-task-cap"
        type="number"
        class="input-sm"
        min="0"
        step="0.05"
        value={$settings.model.default_task_cap_usd ?? 0}
        onchange={(e) =>
          saveSetting(
            "model",
            { default_task_cap_usd: parseFloat((e.target as HTMLInputElement).value) || 0 },
            { event: e },
          )}
      />
    </div>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">Failure threshold</span>
        <span class="setting-desc">Circuit breaker trips after this many consecutive action failures in a task.</span>
      </div>
      <input
        type="number"
        class="input-sm"
        min="1"
        max="20"
        step="1"
        value={$settings.model.max_consecutive_failures}
        onchange={(e) =>
          saveSetting(
            "model",
            {
              max_consecutive_failures: parseInt((e.target as HTMLInputElement).value, 10) || 1,
            },
            { event: e },
          )}
      />
    </div>
  </section>

  <!--Adding a reset button to clear all settings and return to defaults, with a confirmation prompt to prevent accidental resets -->
  <section class="settings-group">
    <h3>{$_("settings.reset_header")}</h3>

    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.reset_label")}</span>
        <span class="setting-desc">
          {$_("settings.reset_desc")}
        </span>
      </div>

      <button class="btn-save" onclick={handleReset}>
        {$_("settings.reset_button")}
      </button>
    </div>
  </section>

  <section class="settings-group">
    <h3>{$_("settings.debug")}</h3>
    <div class="setting-row">
      <div class="setting-info">
        <span class="setting-label">{$_("settings.notifications")}</span>
        <span class="setting-desc">{$_("settings.notifications_desc")}</span>
      </div>
      <button class="btn-save" onclick={testNotification}>{$_("settings.test_popup")}</button>
    </div>
    {#if notificationToast}
      <div class="root-toast root-toast-warning" role="status">{notificationToast}</div>
    {/if}
  </section>

  <LazyPanel load={() => import("./CalendarIntegrationPanel.svelte")} />
  <LazyPanel load={() => import("./EmailIntegrationPanel.svelte")} />
  <LazyPanel load={() => import("./SshIntegrationPanel.svelte")} />
  <LazyPanel load={() => import("./McpServersPanel.svelte")} />
  <LazyPanel load={() => import("./ScheduledRunsPanel.svelte")} />
  <LazyPanel load={() => import("./PeerMeshPanel.svelte")} />
  <LazyPanel load={() => import("./AirHandoffPanel.svelte")} />
  <LazyPanel load={() => import("./ReceiptsPanel.svelte")} />
  <LazyPanel load={() => import("./TimelinePanel.svelte")} />
  <LazyPanel load={() => import("./VoiceShortcutsPanel.svelte")} />
  <LazyPanel load={() => import("./YourDataPanel.svelte")} />
  <LazyPanel load={() => import("./LiveCompanionPanel.svelte")} />
  <LazyPanel load={() => import("./LocalModelsPanel.svelte")} />
  <LazyPanel load={() => import("./OffersPanel.svelte")} />
  <LazyPanel load={() => import("./PassingNotesPanel.svelte")} />
  <LazyPanel load={() => import("./OptionalParts.svelte")} />
  <LazyPanel load={() => import("./RemoveHelioxFiles.svelte")} />
  <LazyPanel load={() => import("./ConnectionsPanel.svelte")} />
</div>

<style>
  .settings-panel {
    height: 100%;
    overflow-y: auto;
    padding: 16px;
  }

  h2 {
    font-size: 14px;
    font-weight: 600;
    margin-bottom: 16px;
  }

  .settings-group {
    margin-bottom: 20px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    overflow: hidden;
  }

  .audit-log-section {
    height: 420px;
  }

  h3 {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.8px;
    color: var(--text-muted);
    padding: 10px 14px;
    background: var(--bg-tertiary);
    border-bottom: 1px solid var(--border);
  }

  .settings-subheading {
    margin: 0;
    padding: 10px 14px 4px;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-primary);
    border-top: 1px solid var(--border);
  }

  .setting-section-note {
    margin: 0;
    padding: 0 14px 10px;
    font-size: 11px;
    line-height: 1.4;
    color: var(--text-muted);
  }

  .typed-decision-field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
  }

  .typed-decision-field .input-md {
    width: 100%;
  }

  .typed-decision-save {
    padding: 6px 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-tertiary);
    color: var(--text-primary);
    cursor: pointer;
    flex-shrink: 0;
  }

  .typed-decision-save:disabled {
    cursor: wait;
    opacity: 0.6;
  }

  /* The row family: Settings' rows, labels, descriptions, switches, inputs and buttons. Components shown inside
     Settings (ProfileSharing, PlannerModel, TalkModel, the LazyPanel panels...) use these class names without
     styling them, and Svelte keeps a component's styles to its own markup, so these rules are global within
     .settings-panel. :where() keeps every one of them at the weight of a single class, so a panel that styles its
     own rows keeps its values. The Visual Regression suite fails if any row in Settings is left without this
     layout (tests/visual/settings-rows.spec.ts). */
  :global(:where(.settings-panel) .setting-row) {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
  }

  :global(:where(.settings-panel) .setting-row:where(:last-child)) {
    border-bottom: none;
  }

  :global(:where(.settings-panel) .setting-info) {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  :global(:where(.settings-panel) .setting-label) {
    font-size: 13px;
    font-weight: 500;
  }

  :global(:where(.settings-panel) .setting-desc) {
    font-size: 11px;
    color: var(--text-muted);
  }

  :global(:where(.settings-panel) .toggle) {
    width: 40px;
    height: 22px;
    border-radius: 11px;
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    position: relative;
    transition: all 0.2s;
    cursor: pointer;
    flex-shrink: 0;
  }

  :global(:where(.settings-panel) .toggle:where(.active)) {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
  }

  :global(:where(.settings-panel) .toggle-knob) {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: white;
    transition: transform 0.2s;
  }

  :global(:where(.settings-panel) :where(.toggle.active) .toggle-knob) {
    transform: translateX(18px);
  }

  .btn-group {
    display: flex;
    gap: 2px;
    background: var(--bg-primary);
    border-radius: var(--radius-sm);
    padding: 2px;
  }

  .btn-group button {
    padding: 4px 12px;
    font-size: 11px;
    color: var(--text-secondary);
    background: transparent;
    border-radius: 4px;
    transition: all 0.15s;
  }

  .btn-group button:hover {
    color: var(--text-primary);
  }

  .btn-group button.active {
    background: var(--accent);
    color: var(--on-accent);
  }

  :global(:where(.settings-panel) .input-sm) {
    width: 80px;
    padding: 5px 8px;
    font-size: 13px;
    background: var(--bg-primary);
    color: var(--text-primary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    text-align: right;
  }

  :global(:where(.settings-panel) .input-md) {
    width: 160px;
    padding: 5px 8px;
    font-size: 13px;
    background: var(--bg-primary);
    color: var(--text-primary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  .restriction-editor {
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
  }

  .restriction-editor:last-child {
    border-bottom: none;
  }

  .restriction-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin: 8px 0;
  }

  .restriction-chip {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 3px 4px 3px 10px;
    background: var(--bg-tertiary);
    border-radius: 12px;
    font-size: 12px;
  }

  .restriction-chip code {
    font-family: var(--font-mono);
    color: var(--text-primary);
  }

  .chip-remove {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    color: var(--text-secondary);
    font-size: 13px;
    line-height: 1;
  }

  .chip-remove:hover {
    background: var(--danger-bg);
    color: var(--danger);
  }

  .restriction-empty {
    font-size: 12px;
    color: var(--text-secondary);
  }

  .restriction-add-row {
    display: flex;
    gap: 6px;
  }

  .restriction-add-row .input-md {
    flex: 1;
    width: auto;
  }

  .api-key-field {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 4px;
  }

  .api-key-row {
    display: flex;
    gap: 6px;
    align-items: center;
  }

  :global(:where(.settings-panel) .btn-save) {
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
    color: var(--on-accent);
    background: var(--accent);
    border-radius: var(--radius-sm);
    transition: all 0.15s;
    white-space: nowrap;
  }

  :global(:where(.settings-panel) .btn-save:where(:hover:not(:disabled))) {
    background: var(--accent-hover);
    color: var(--on-accent);
  }

  :global(:where(.settings-panel) .btn-save:where(:disabled)) {
    cursor: not-allowed;
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    border: 1px solid var(--border);
  }

  .subscription-notice,
  .usage-strip {
    padding: 10px 14px;
    color: var(--text-secondary);
    background: color-mix(in srgb, var(--accent) 8%, transparent);
    border-bottom: 1px solid var(--border);
    font-size: 11px;
    line-height: 1.5;
  }

  .subscription-status-copy {
    max-width: min(620px, 70%);
  }

  .status-ok,
  .status-warning {
    font-size: 12px;
    font-weight: 700;
  }

  .status-ok {
    color: var(--success);
  }

  .status-warning {
    color: var(--warning);
  }

  .subscription-actions {
    display: flex;
    gap: 6px;
  }

  :global(:where(.settings-panel) .btn-secondary) {
    padding: 5px 12px;
    color: var(--text-primary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    font-size: 12px;
  }

  :global(:where(.settings-panel) .btn-secondary:where(:disabled)) {
    cursor: not-allowed;
    opacity: 0.55;
  }

  .subscription-message {
    margin: 0;
    padding: 8px 14px;
    color: var(--text-secondary);
    border-bottom: 1px solid var(--border);
    font-size: 11px;
  }

  .subscription-model-input {
    width: 240px;
  }

  .btn-group button:disabled {
    cursor: not-allowed;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
  }

  .settings-banner {
    position: sticky;
    top: 0;
    z-index: 5;
    margin: 0 0 12px;
    padding: 10px 14px;
    font-size: 12px;
    line-height: 1.5;
    border: 1px solid var(--border);
    background: var(--bg-secondary);
  }

  .settings-banner ul {
    margin: 6px 0 0;
    padding-left: 18px;
  }

  .settings-banner-error {
    color: var(--danger);
    border-color: color-mix(in srgb, var(--danger) 40%, transparent);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
  }

  .settings-banner-info {
    color: var(--accent);
    border-color: color-mix(in srgb, var(--accent) 40%, transparent);
    background: color-mix(in srgb, var(--accent) 10%, transparent);
  }

  /* Root Access Toast & Banner */
  .root-toast {
    padding: 10px 14px;
    font-size: 12px;
    font-weight: 600;
    border-radius: 0;
    animation: toastSlide 0.3s ease-out;
  }

  .root-toast-warning {
    background: color-mix(in srgb, var(--warning) 12%, transparent);
    color: var(--warning);
    border-bottom: 1px solid color-mix(in srgb, var(--warning) 30%, transparent);
  }

  .root-toast-success {
    background: color-mix(in srgb, var(--success) 12%, transparent);
    color: var(--success);
    border-bottom: 1px solid color-mix(in srgb, var(--success) 30%, transparent);
  }

  /* A change the person did not approve: left as it was, said quietly. */
  .root-toast.root-toast-quiet {
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    font-weight: 500;
    border-bottom: 1px solid var(--border);
  }

  @keyframes toastSlide {
    from {
      opacity: 0;
      transform: translateY(-6px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  .gesture-cursor-warning {
    margin: 0;
    padding: 10px 14px;
    font-size: 11px;
    line-height: 1.4;
    color: var(--warning);
    background: color-mix(in srgb, var(--warning) 8%, transparent);
    border-bottom: 1px solid var(--border);
  }

  .hotkey-status {
    margin-top: 3px;
    font-size: 11px;
    color: var(--success);
  }

  .hotkey-status.unsupported {
    color: var(--warning);
  }

  .gaze-status-row {
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 10px 14px;
    background: color-mix(in srgb, var(--warning) 6%, transparent);
  }

  .gaze-status-row.active {
    background: color-mix(in srgb, var(--success) 8%, transparent);
  }

  .gaze-status-row.error {
    background: color-mix(in srgb, var(--danger) 8%, transparent);
  }

  .gaze-status-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
    background: var(--warning);
  }

  .gaze-status-row.active .gaze-status-dot {
    background: var(--success);
  }

  .gaze-status-row.error .gaze-status-dot {
    background: var(--danger);
  }

  .gaze-status-copy {
    min-width: 0;
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .gaze-status-copy strong {
    font-size: 11px;
    text-transform: capitalize;
  }

  .gaze-status-copy span {
    color: var(--text-muted);
    font-size: 10px;
    line-height: 1.35;
  }

  .gaze-open-command {
    flex-shrink: 0;
    padding: 6px 10px;
    border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
    border-radius: 6px;
    background: color-mix(in srgb, var(--accent) 10%, transparent);
    color: var(--text-primary);
    font-size: 10px;
    font-weight: 600;
    cursor: pointer;
  }

  .gaze-open-command:hover {
    background: color-mix(in srgb, var(--accent) 18%, transparent);
  }

  .root-status-banner {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    background: color-mix(in srgb, var(--warning) 8%, transparent);
    border-bottom: 1px solid var(--border);
  }

  .root-icon {
    font-size: 18px;
    flex-shrink: 0;
  }

  .root-status-info {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
    flex: 1;
  }

  .root-status-title {
    font-size: 12px;
    font-weight: 600;
    color: var(--warning);
  }

  .root-status-desc {
    font-size: 11px;
    color: var(--text-muted);
    line-height: 1.3;
  }

  :global(:where(.settings-panel) .security-setting-status) {
    margin-top: 3px;
    font-size: 11px;
    color: var(--text-muted);
  }

  .snapshot-status-banner {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    background: color-mix(in srgb, var(--danger) 8%, transparent);
    border-bottom: 1px solid color-mix(in srgb, var(--danger) 22%, transparent);
  }

  .snapshot-status-title {
    font-size: 12px;
    font-weight: 600;
    color: var(--danger);
  }

  .elevation-button {
    flex-shrink: 0;
    padding: 7px 11px;
    border: 1px solid color-mix(in srgb, var(--warning) 48%, transparent);
    border-radius: 6px;
    background: color-mix(in srgb, var(--warning) 12%, transparent);
    color: var(--warning);
    font-size: 11px;
    font-weight: 700;
    cursor: pointer;
  }

  .elevation-button:hover:not(:disabled) {
    background: color-mix(in srgb, var(--warning) 20%, transparent);
  }

  .elevation-button-danger {
    border-color: color-mix(in srgb, var(--danger) 50%, transparent);
    background: color-mix(in srgb, var(--danger) 12%, transparent);
    color: var(--danger);
  }

  .elevation-button:disabled {
    cursor: wait;
    opacity: 0.65;
  }

  .elevation-message {
    padding: 8px 14px;
    border-bottom: 1px solid color-mix(in srgb, var(--warning) 24%, transparent);
    background: color-mix(in srgb, var(--warning) 7%, transparent);
    color: var(--text-secondary);
    font-size: 11px;
  }

  .dry-run-status-banner {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    background: color-mix(in srgb, var(--success) 8%, transparent);
    border-bottom: 1px solid color-mix(in srgb, var(--success) 22%, transparent);
  }

  .dry-run-status-title {
    font-size: 12px;
    font-weight: 600;
    color: var(--success);
  }

  .api-key-status {
    margin: 0;
    color: var(--text-secondary);
    font-size: 11px;
    text-align: right;
  }

  .api-key-error {
    margin: 0;
    text-align: right;
    max-width: 520px;
    color: var(--danger);
    font-size: 11px;
    line-height: 1.4;
  }
</style>
