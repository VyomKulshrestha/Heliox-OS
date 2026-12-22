<script lang="ts">
  import { onDestroy, onMount, untrack } from "svelte";
  import { call } from "../api/daemon";
  import { invoke } from "../api/invoke";
  import { isNativeTauriRuntime } from "../hotkey";
  import { session } from "../stores/session";
  import heliosMark from "../../assets/heliox-mark.webp";
  import {
    afterSetup,
    applyPendingVoice,
    catalog,
    defaultChoice,
    failedGroups,
    formatMb,
    GREET_KEY,
    keptGroups,
    languageNote,
    licenceName,
    pendingModels,
    pocketVoiceCredit,
    pendingVoice,
    pythonSentence,
    savePendingModels,
    savePendingVoice,
    screenFor,
    sizePhrase,
    speechModels,
    stepLabel,
    totalMb,
    updateSummary,
    voiceLanguage,
    voiceMachine,
    voiceOptions,
    voicePick,
    voiceWhere,
    type GroupId,
    type SetupState,
  } from "../firstRun";

  interface Props {
    /** For tests and previews: the state to show instead of asking the desktop app. */
    initial?: SetupState | null;
    /** For tests: how the daemon is called once it is up. */
    daemonCall?: (method: string, params: Record<string, unknown>) => Promise<{ status?: string } | undefined>;
  }

  let { initial = null, daemonCall = (method, params) => call(method, params) }: Props = $props();
  const storage = typeof localStorage !== "undefined" ? localStorage : null;
  const models = speechModels();
  let chosenModels = $state<string[]>([]);
  let followUpRunning = false;

  const platform = typeof navigator !== "undefined" ? navigator.platform : "";
  let setupState = $state<SetupState | null>(untrack(() => initial));
  const groups = $derived(catalog(platform, setupState?.gpu ?? ""));
  let chosen = $state<GroupId[]>(
    defaultChoice(
      untrack(() => groups),
      false,
    ),
  );
  // Heliox's own voice: the daemon's table picks it by the computer and the language; the person may pick the other.
  const language = voiceLanguage(typeof navigator !== "undefined" ? navigator.language : "en");
  let pickedVoice = $state<string | null>(null); // null: the table's pick, which follows the groups ticked
  const machine = $derived(voiceMachine(platform, setupState?.gpu ?? "", chosen));
  const tablePick = $derived(voicePick(machine, language));
  const voices = $derived(voiceOptions(machine, language));
  const voiceEngine = $derived(
    pickedVoice && voices.some((v) => v.engine === pickedVoice) ? pickedVoice : tablePick.voice.engine,
  );
  let startError = $state("");
  let dismissed = $state(false);
  let showDetails = $state(false);
  let unlisten: (() => void) | null = null;

  const screen = $derived(dismissed ? "hidden" : screenFor(setupState));
  // A failed update is retried as an update (planned again first), never as a fresh setup.
  const updateFailed = $derived(screen === "failed" && (setupState?.steps ?? []).some((s) => s.id === "update"));

  onMount(async () => {
    if (initial || !isNativeTauriRuntime()) return;
    try {
      const { listen } = await import("@tauri-apps/api/event");
      unlisten = await listen<SetupState>("setup-progress", (event) => {
        setupState = event.payload;
      });
      setupState = await invoke<SetupState>("setup_status");
    } catch {
      setupState = null; // an older desktop build without first-run setup
    }
    try {
      const devices = await navigator.mediaDevices?.enumerateDevices?.();
      if (devices?.some((d) => d.kind === "audioinput")) chosen = defaultChoice(groups, true);
    } catch {
      /* no microphone information: voice stays unselected */
    }
  });

  onDestroy(() => unlisten?.());

  // After setup, once the daemon it started is connected: the ticked speech models, then the first conversation.
  $effect(() => {
    const phase = setupState?.phase;
    if (!$session.daemonConnected || followUpRunning) return;
    if (phase && phase !== "done" && phase !== "installed") return;
    const pending = pendingModels(storage);
    const greet = storage?.getItem(GREET_KEY) === "1";
    const voice = pendingVoice(storage);
    if (!pending.length && !greet && !voice) return;
    followUpRunning = true;
    void (async () => {
      // The voice first: the first thing Heliox says is then already in the voice the person picked.
      if (voice && (await applyPendingVoice(daemonCall, voice))) savePendingVoice(storage, null);
      const left = await afterSetup(daemonCall, pending, greet);
      savePendingModels(storage, left);
      try {
        storage?.removeItem(GREET_KEY);
      } catch {
        /* storage unavailable */
      }
      followUpRunning = false;
    })();
  });

  function toggleModel(id: string, on: boolean) {
    chosenModels = on ? [...new Set([...chosenModels, id])] : chosenModels.filter((m) => m !== id);
  }

  function toggle(id: GroupId, on: boolean) {
    chosen = on ? [...new Set([...chosen, id])] : chosen.filter((g) => g !== id);
  }

  async function updateStep(command: "setup_update_plan" | "setup_update_apply") {
    startError = "";
    try {
      await invoke(command);
    } catch (error) {
      startError = error instanceof Error ? error.message : String(error);
    }
  }

  async function repair() {
    startError = "";
    try {
      await invoke("setup_repair");
    } catch (error) {
      startError = error instanceof Error ? error.message : String(error);
    }
  }

  async function updateLater() {
    try {
      setupState = await invoke<SetupState>("setup_update_later");
    } catch {
      dismissed = true;
    }
  }

  async function start(selection: GroupId[]) {
    startError = "";
    // Kept until the daemon is up and has been asked for each (it is the only downloader of speech models).
    if (screen === "choose") {
      savePendingModels(storage, selection.includes("voice") ? chosenModels : []);
      // Only a voice picked over the table's is sent: the daemon applies the same table to the rest.
      const other = selection.includes("voice") && voiceEngine !== tablePick.voice.engine;
      const voice = voices.find((v) => v.engine === voiceEngine);
      savePendingVoice(storage, other && voice ? { engine: voice.engine, voice: voice.default_voice } : null);
      try {
        storage?.setItem(GREET_KEY, "1");
      } catch {
        /* storage unavailable: the daemon still offers the first conversation as a card */
      }
    }
    try {
      await invoke("setup_run", { groups: selection });
    } catch (error) {
      startError = error instanceof Error ? error.message : String(error);
    }
  }
</script>

{#if screen !== "hidden"}
  <div class="first-run" role="dialog" aria-modal="true" aria-labelledby="first-run-title">
    <div class="panel" style:--mark="url({heliosMark})">
      {#if screen === "repair"}
        <h2 id="first-run-title">Repair Heliox</h2>
        <p>
          Heliox's environment on this computer no longer starts: its Python was removed or upgraded, or part of it was
          deleted. Repair builds it again{setupState?.update?.groups?.length ? " with the same parts" : ""}; your
          settings, memory and other data are not touched.
        </p>
        <p class="python">{keptGroups(setupState?.update, groups)}</p>
        <div class="actions">
          <button onclick={updateLater}>Not now</button>
          <button class="primary" onclick={repair}>Repair Heliox</button>
        </div>
      {:else if screen === "update" || screen === "planning"}
        <h2 id="first-run-title">Update Heliox</h2>
        <p>
          This app is version {setupState?.update?.target}; the Heliox installed on this computer is
          {setupState?.update?.installed}. Nothing changes until you press Update. If the update does not install
          cleanly, Heliox puts the current version back.
        </p>
        <p class="python">{keptGroups(setupState?.update, groups)}</p>
        {#if screen === "planning"}
          <p>Working out what changes…</p>
        {:else if setupState?.update?.planned}
          <p class="python">{updateSummary(setupState?.update)}</p>
          <ul class="changes" aria-label="Packages that change">
            {#each setupState.update.changes as change (change.name)}
              <li>
                <span class="group-name">{change.name}</span>
                <span class="size">{change.from ? `${change.from} → ${change.to}` : `new: ${change.to}`}</span>
              </li>
            {/each}
          </ul>
        {/if}
        <div class="actions">
          <button onclick={updateLater}>Not now</button>
          {#if setupState?.update?.planned}
            <button class="primary" onclick={() => updateStep("setup_update_apply")}>Update</button>
          {:else}
            <button class="primary" onclick={() => updateStep("setup_update_plan")} disabled={screen === "planning"}>
              See what changes
            </button>
          {/if}
        </div>
      {:else if screen === "choose"}
        <h2 id="first-run-title">Set up Heliox</h2>
        <p>
          Heliox installs its core first ({sizePhrase("core", platform)}, from PyPI). Choose anything else you want now;
          you can add the rest later in Settings.
        </p>
        <p class="python">{pythonSentence(setupState?.python, platform)}</p>
        <ul class="groups">
          {#each groups as group (group.id)}
            <li>
              <label>
                <input
                  type="checkbox"
                  checked={chosen.includes(group.id)}
                  onchange={(e) => toggle(group.id, (e.currentTarget as HTMLInputElement).checked)}
                />
                <span class="group-text">
                  <span class="group-name">{group.label} <span class="size">{formatMb(group.downloadMb)}</span></span>
                  <span class="group-gives">{group.gives}</span>
                  <span class="group-source">From {group.source}.{group.note ? ` ${group.note}` : ""}</span>
                </span>
              </label>
              {#if group.id === "voice"}
                <ul class="models" aria-label="Heliox's voice">
                  {#each voices as voice (voice.engine)}
                    <li>
                      <label class:disabled={!chosen.includes("voice")}>
                        <input
                          type="radio"
                          name="first-run-voice"
                          value={voice.engine}
                          disabled={!chosen.includes("voice")}
                          checked={voiceEngine === voice.engine}
                          onchange={() => (pickedVoice = voice.engine)}
                        />
                        <span class="group-text">
                          <span class="group-name"
                            >Heliox's voice: {voice.title} ({voice.default_voice}), {voiceWhere(voice, machine)}
                            <span class="size">{formatMb(voice.download_bytes / 1_000_000)}</span></span
                          >
                          <span class="group-gives"
                            >{voice.engine === tablePick.voice.engine
                              ? `Picked for this computer. ${tablePick.why}`
                              : "You can pick this voice instead."}
                            {voice.size_note}</span
                          >
                          <span class="group-source"
                            >From {voice.source}. Licence {licenceName(voice.licence)}.{voice.attribution
                              ? ` ${voice.attribution}`
                              : ""}{voice.engine === "pocket_tts"
                              ? ` ${pocketVoiceCredit(voice.default_voice)}`
                              : ""}</span
                          >
                        </span>
                      </label>
                    </li>
                  {/each}
                </ul>
              {/if}
              {#if group.id === "voice" && models.length}
                <ul class="models" aria-label="Speech models">
                  {#each models as model (model.id)}
                    <li>
                      <label class:disabled={!chosen.includes("voice")}>
                        <input
                          type="checkbox"
                          disabled={!chosen.includes("voice")}
                          checked={chosen.includes("voice") && chosenModels.includes(model.id)}
                          onchange={(e) => toggleModel(model.id, (e.currentTarget as HTMLInputElement).checked)}
                        />
                        <span class="group-text">
                          <span class="group-name"
                            >{model.title} <span class="size">{formatMb(model.size_bytes / 1_000_000)}</span></span
                          >
                          <span class="group-gives">{model.purpose} {languageNote(model)}.</span>
                          <span class="group-source">From {model.source}. Licence {model.licence}.</span>
                        </span>
                      </label>
                    </li>
                  {/each}
                </ul>
              {/if}
            </li>
          {/each}
        </ul>
        <div class="actions sticky">
          <span class="total"
            >Download: {formatMb(totalMb(groups, chosen, setupState?.python, platform, models, chosenModels))} in all</span
          >
          <button
            class="primary"
            onclick={() => start(chosen)}
            disabled={!setupState?.python?.kind || setupState.python.kind === "none"}
          >
            Set up Heliox
          </button>
        </div>
      {:else}
        <h2 id="first-run-title">
          {screen === "installing"
            ? setupState?.phase === "updating"
              ? "Updating Heliox"
              : "Setting up Heliox"
            : screen === "failed"
              ? "Setup stopped"
              : "Heliox is ready"}
        </h2>
        {#if screen === "done"}
          <p>
            Some optional parts could not be installed. Heliox works without them; you can retry now or later in
            Settings.
          </p>
        {/if}
        <ol class="steps">
          {#each setupState?.steps ?? [] as step (step.id)}
            <li class="step {step.status}">
              <span class="step-name">{stepLabel(step.id, groups)}</span>
              <span class="step-status">{step.status === "running" ? "working" : step.status}</span>
              {#if step.message}<span class="step-message">{step.message}</span>{/if}
              {#if step.status === "running" && step.detail}<span class="step-detail">{step.detail}</span>{/if}
              {#if step.hint}<span class="step-hint">{step.hint}</span>{/if}
            </li>
          {/each}
        </ol>
        {#if screen !== "installing"}
          <div class="actions">
            <button class="link" onclick={() => (showDetails = !showDetails)}>
              {showDetails ? "Hide details" : "Show details"}
            </button>
            {#if screen === "done"}
              <button onclick={() => (dismissed = true)}>Continue</button>
            {/if}
            {#if updateFailed}
              <button onclick={updateLater}>Keep the current version</button>
            {/if}
            <button
              class="primary"
              onclick={() =>
                updateFailed
                  ? updateStep("setup_update_plan")
                  : start(screen === "done" && setupState ? failedGroups(setupState) : chosen)}
            >
              Retry
            </button>
          </div>
          {#if showDetails}
            <pre class="log">{(setupState?.log_tail ?? []).join("\n")}</pre>
          {/if}
        {/if}
      {/if}
      {#if startError}<p class="error" role="alert">{startError}</p>{/if}
    </div>
  </div>
{/if}

<style>
  /* Left-aligned in the window, one column up to 640 px, with the mark beside the heading. */
  .first-run {
    position: fixed;
    inset: 0;
    z-index: 1100;
    display: grid;
    align-items: start;
    justify-items: start;
    padding: 32px;
    background: var(--bg-primary);
  }

  .panel {
    width: min(640px, 100%);
    max-height: calc(100vh - 64px);
    overflow-y: auto;
    padding: 22px 24px 0;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-secondary);
  }

  h2 {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 0 0 10px;
    font-size: var(--text-lg);
  }

  h2::before {
    content: "";
    flex: none;
    width: 32px;
    height: 32px;
    background: var(--mark) center / contain no-repeat;
  }

  p {
    margin: 0 0 10px;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    line-height: 1.5;
  }

  .python {
    color: var(--text-primary);
  }

  .groups,
  .steps {
    display: grid;
    gap: 8px;
    margin: 12px 0;
    padding: 0;
    list-style: none;
  }

  /* Rows divided by one rule each, no boxes. */
  .groups {
    gap: 0;
  }

  .groups label {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 10px 0;
    border-top: 1px solid var(--border);
    cursor: pointer;
  }

  .changes {
    display: grid;
    gap: 4px;
    max-height: 220px;
    margin: 0 0 12px;
    padding: 0;
    overflow-y: auto;
    list-style: none;
  }

  .changes li {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    padding: 4px 8px;
    border-bottom: 1px solid var(--border);
  }

  .models {
    display: grid;
    gap: 6px;
    margin: 6px 0 0 26px;
    padding: 0;
    list-style: none;
  }

  .models label {
    padding: 8px 0;
  }

  .models label.disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  .groups input {
    margin-top: 3px;
    accent-color: var(--accent);
  }

  .group-text {
    flex: 1;
    display: grid;
    gap: 2px;
  }

  /* The name on the left and its size on the right, in the mono face, so sizes line up down the list. */
  .group-name {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    color: var(--text-primary);
    font-size: var(--text-md);
    font-weight: 600;
  }

  .size {
    flex: none;
    color: var(--text-secondary);
    font-family: var(--font-mono);
    font-size: var(--text-sm);
    font-variant-numeric: tabular-nums;
    font-weight: 400;
  }

  .group-source,
  .step-detail {
    color: var(--text-muted);
    font-size: var(--text-xs, 12px);
    font-weight: 400;
  }

  .group-gives,
  .step-message {
    color: var(--text-secondary);
    font-size: var(--text-base);
  }

  .step {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 2px 12px;
    padding: 8px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md, 8px);
  }

  .step-message,
  .step-detail,
  .step-hint {
    grid-column: 1 / -1;
  }

  .step-status {
    color: var(--text-muted);
    font-size: var(--text-xs, 12px);
  }

  .step.done .step-status {
    color: var(--success);
  }

  .step.failed .step-status,
  .step-hint,
  .error {
    color: var(--danger);
  }

  .step-hint {
    font-size: var(--text-sm);
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    justify-content: flex-end;
    padding-bottom: 22px;
  }

  /* While choosing, the total stays in view: the footer sticks to the bottom of the panel. */
  .actions.sticky {
    position: sticky;
    bottom: 0;
    padding: 12px 0 22px;
    border-top: 1px solid var(--border);
    background: var(--bg-secondary);
  }

  .total {
    margin-right: auto;
    color: var(--text-primary);
    font-family: var(--font-mono);
    font-size: var(--text-sm);
    font-variant-numeric: tabular-nums;
  }

  button {
    padding: 8px 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md, 8px);
    color: var(--text-primary);
    background: var(--bg-tertiary);
    font: inherit;
    cursor: pointer;
  }

  button.primary {
    border-color: var(--accent);
    color: var(--on-accent);
    background: var(--accent);
  }

  button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  button.link {
    margin-right: auto;
    padding: 0;
    border: 0;
    color: var(--accent);
    background: none;
    text-decoration: underline;
  }

  .log {
    max-height: 200px;
    overflow: auto;
    margin: 10px 0 0;
    padding: 10px;
    border-radius: var(--radius-md, 8px);
    color: var(--text-secondary);
    background: var(--bg-tertiary);
    font-size: var(--text-xs, 12px);
    white-space: pre-wrap;
  }
</style>
