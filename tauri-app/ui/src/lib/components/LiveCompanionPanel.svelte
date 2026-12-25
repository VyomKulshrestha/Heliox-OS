<script lang="ts">
  /** Settings for Heliox Live: on or off, how readily it speaks, what it may perceive, which catches it makes. */
  import { onMount, tick } from "svelte";
  import { _ } from "svelte-i18n";
  import { call } from "../api/daemon";
  import { settings } from "../stores/settings";
  import { NOT_CHANGED } from "../api/configSync";
  import { typedTextGoes } from "../utils/typedTextGoes";
  import LiveShellCheck from "./LiveShellCheck.svelte";
  import AppAccess from "./AppAccess.svelte";

  type Kind = { kind: string; label: string };
  type Timing = {
    mid_sentence_seconds: number;
    boundary_seconds: number;
    default_seconds: number;
    learned_from: number;
    cut_offs: number;
    well_timed: number;
  };
  type Pack = {
    name: string;
    ok: boolean;
    problems: string[];
    admitted: number;
    held_back: { id: string; problems: string[] }[];
  };
  type Catches = { packs: Pack[]; rules: number; held_back: number };
  type ReaderState = { state: string; message: string; settings_url: string };
  type Status = {
    status: string;
    kinds?: Kind[];
    reads_focused_text?: boolean;
    focused_text?: ReaderState;
    timing?: Timing;
    catches?: Catches;
    held_back?: HeldKind[];
    blind_spots?: BlindSpot[];
    answers?: Answer[];
    answers_of_last?: number;
  };
  /** Per kind, counts only (pilot.live.engine.LiveCompanion.answers): no card text, no evidence. */
  type Answer = {
    kind: string;
    label: string;
    raised: number;
    spoken: number;
    thanks: number;
    not_now: number;
    muted_from_card: number;
    not_now_days: number;
    quiet: boolean;
    muted: boolean;
  };
  /** An app Live cannot see into, with the one sentence that says what would let it (pilot.live.blind_spots). */
  type BlindSpot = { app: string; sentence: string };
  type HeldKind = { kind: string; label: string; sentence: string; seconds_left: number };

  let kinds = $state<Kind[]>([]);
  let timing = $state<Timing | null>(null);
  let catches = $state<Catches | null>(null);
  let notNowHolds = $state<HeldKind[]>([]);
  let blindSpots = $state<BlindSpot[]>([]);
  let answers = $state<Answer[]>([]);
  let answersOfLast = $state(20);

  function plural(count: number, one: string, many: string): string {
    return `${count} ${count === 1 ? one : many}`;
  }

  /** "2 raised (1 said aloud): 1 thanks, 1 not now. "Not now" on 2 days this week: shown, not spoken." */
  function answerLine(item: Answer): string {
    const parts: string[] = [];
    if (item.raised) {
      const said = item.spoken ? ` (${item.spoken} said aloud)` : "";
      const replies = [
        item.thanks ? `${item.thanks} thanks` : "",
        item.not_now ? `${item.not_now} not now` : "",
        item.muted_from_card ? `${item.muted_from_card} don't mention these` : "",
      ].filter(Boolean);
      parts.push(`${item.raised} raised${said}: ${replies.length ? replies.join(", ") : "no answer"}.`);
    }
    if (item.not_now_days) {
      const quiet = item.quiet ? ": shown, not spoken" : "";
      parts.push(`"Not now" on ${plural(item.not_now_days, "day", "days")} this week${quiet}.`);
    }
    if (item.muted) parts.push("Muted.");
    return parts.join(" ");
  }

  function timeLeft(seconds: number): string {
    const minutes = Math.max(1, Math.round(seconds / 60));
    return minutes === 1 ? "about a minute left" : `${minutes} minutes left`;
  }

  async function undoHold(kind: string) {
    try {
      const status = await call<Status>("live_set", { unsnooze: kind });
      if (status.status === "ok") notNowHolds = status.held_back ?? [];
    } catch {
      /* the hold ends by itself */
    }
  }
  let readsFocusedText = $state(true);
  let reader = $state<ReaderState | null>(null);
  let error = $state("");
  // Turning Live or a capture on asks once, in the daemon's approval dialog; without approval nothing changed.
  let notChanged = $state(false);
  let saving = $state(false);

  let cfg = $derived(
    $settings.live ?? {
      enabled: false,
      level: "balanced",
      read_focused_text: true,
      ocr_fallback: false,
      listen_to_speech: true,
      personal_timing: true,
      grounded_checks: false,
      grounded_model: "qwen3.5:4b",
      muted_kinds: [],
    },
  );
  let mode = $derived(cfg.app_mode ?? "except");
  // "Which apps may Heliox read?" is asked the first time Live is turned on, and when Live was turned on some other
  // way (by voice, or in the settings file) before anyone chose. Until there is an answer Heliox reads nothing by
  // itself. Turning Live on after "None for now" asks again, since Live would have nothing to read.
  let asking = $state(false);
  let toggleButton = $state<HTMLButtonElement | null>(null);
  $effect(() => {
    if (cfg.enabled && mode === "") asking = true;
  });

  async function toggleLive() {
    if (!cfg.enabled && (mode === "" || mode === "none")) {
      asking = !asking;
      if (asking) {
        await tick();
        document.getElementById("live-ask")?.focus();
      }
      return;
    }
    await save({ enabled: !cfg.enabled });
    if (!cfg.enabled) asking = false;
  }

  /** The question is answered or put off: turn Live on with the choice, or leave it as it is. */
  async function endAsking(turnOn: boolean) {
    if (turnOn) {
      await save({ enabled: true });
      if (!cfg.enabled) return;
    }
    asking = false;
    await tick();
    toggleButton?.focus();
  }

  let learnsTiming = $derived(cfg.personal_timing !== false);
  // What is listened to, in one plain sentence for the model this person chose (pilot.live, pilot.system.addressing).
  let listeningNote = $derived(
    listenedTo($settings.model?.provider ?? "", $settings.model?.cloud_provider ?? "", $settings.model_elsewhere ?? ""),
  );

  function listenedTo(provider: string, cloud: string, elsewhere: string): string {
    const heard =
      "Live checks what you say to Heliox. While a conversation is open it also checks sentences said near the " +
      "microphone that were not for Heliox; those give at most a silent card, their words are kept in memory for " +
      "90 seconds, and they are never stored as conversation or sent to any model.";
    if ((provider === "ollama" || provider === "local") && elsewhere)
      return `${heard} What you say to Heliox goes to your language model on another computer (${elsewhere}) with your request; speech that was not for Heliox never does.`;
    if (provider === "ollama" || provider === "local")
      return `${heard} Your language model runs on this computer, so nothing you say leaves it.`;
    const where = cloud ? `the cloud model you chose (${cloud})` : "the cloud model you chose";
    return `${heard} What you say to Heliox goes to ${where} with your request, as it always does; speech that was not for Heliox never does.`;
  }

  // Where the text Live reads goes, for the model this person chose and their share_screen_text.
  let whereTextGoes = $derived(
    typedTextGoes($settings.model ?? {}, $settings.model_elsewhere ?? "", $settings.conversation?.share_screen_text),
  );

  function timingSummary(t: Timing): string {
    if (!t.learned_from)
      return `Still learning how you type. Until then it waits ${t.mid_sentence_seconds} s when you stop mid-sentence and ${t.boundary_seconds} s at the end of a sentence, so it does not cut in while you think.`;
    const pauses = t.learned_from === 1 ? "1 pause" : `${t.learned_from} pauses`;
    let text = `Mid-sentence it now waits ${t.mid_sentence_seconds} s before speaking up, learned from ${pauses}.`;
    if (t.cut_offs)
      text += ` It cut in on you ${t.cut_offs === 1 ? "once" : `${t.cut_offs} times`} and waits longer since.`;
    return text;
  }

  function catchSummary(c: Catches): string {
    const packs = c.packs.length === 1 ? "1 catch pack" : `${c.packs.length} catch packs`;
    const held = c.held_back ? `; ${c.held_back} held back` : "";
    return `${c.rules} rules from ${packs} passed the precision check${held}.`;
  }

  function heldBack(pack: Pack): string {
    const first = pack.held_back[0];
    const why = pack.problems[0] ?? (first ? `${first.id}: ${first.problems[0] ?? ""}` : "");
    return `${pack.name || "a pack"}, ${why}`;
  }

  async function resetTiming() {
    try {
      const status = await call<Status>("live_set", { reset_timing: true });
      if (status.status === "ok") timing = status.timing ?? null;
    } catch {
      error = "Couldn't reset the timing. Is the daemon running?";
    }
  }

  const LEVELS = [
    { value: "quiet", label: "Quiet", hint: "Speaks only for risky things; the rest are cards." },
    { value: "balanced", label: "Balanced", hint: "Speaks at your pauses, about once every two minutes at most." },
    { value: "proactive", label: "Proactive", hint: "Speaks up sooner and more often." },
  ] as const;

  /** Save to the daemon; a checkbox the daemon did not change goes back to the saved state. */
  async function save(values: Record<string, unknown>, event?: Event) {
    saving = true;
    error = "";
    notChanged = false;
    const result = await settings.updateSectionDetailed("live", values);
    saving = false;
    if (result.ok) return;
    const input = event?.currentTarget ?? event?.target;
    if (input instanceof HTMLInputElement && input.type === "checkbox") input.checked = !input.checked;
    if (result.cancelled) notChanged = true;
    else error = result.message;
  }

  // macOS only: shows the system's Accessibility prompt (at most once per run) and reports the new state.
  async function askPermission() {
    try {
      const status = await call<Status>("live_set", { request_permission: true });
      if (status.status === "ok") reader = status.focused_text ?? reader;
    } catch {
      /* the note above still says where to turn it on */
    }
  }

  function toggleKind(kind: string, on: boolean) {
    const muted = new Set(cfg.muted_kinds ?? []);
    if (on) muted.delete(kind);
    else muted.add(kind);
    void save({ muted_kinds: [...muted] });
  }

  onMount(async () => {
    try {
      const status = await call<Status>("live_status");
      if (status.status === "ok") {
        kinds = status.kinds ?? [];
        readsFocusedText = status.reads_focused_text !== false;
        reader = status.focused_text ?? null;
        timing = status.timing ?? null;
        catches = status.catches ?? null;
        notNowHolds = status.held_back ?? [];
        blindSpots = Array.isArray(status.blind_spots) ? status.blind_spots : [];
        answers = Array.isArray(status.answers) ? status.answers : [];
        answersOfLast = typeof status.answers_of_last === "number" ? status.answers_of_last : 20;
      }
    } catch {
      /* shown without the per-kind list until the daemon answers */
    }
  });
</script>

<section class="live-panel" aria-labelledby="live-heading" data-testid="live-panel">
  <div class="section-title">
    <div>
      <h3 id="live-heading">Live companion</h3>
      <p>
        Always on: Heliox notices slips while you work and says so at your next pause, like a colleague looking over
        your shoulder. A weekday that doesn't match its date, a wrong sum, a risky command before you press Enter, a key
        pasted into a chat, an error with its fix. It never acts on its own, and it stays quiet while you talk.
      </p>
    </div>
    <button
      class="toggle"
      class:active={cfg.enabled}
      bind:this={toggleButton}
      onclick={toggleLive}
      disabled={saving}
      aria-label="Live companion"
      aria-pressed={cfg.enabled}
      title="Live companion"
    >
      <span class="toggle-knob"></span>
    </button>
  </div>

  {#if error}<div class="message" role="alert">{error}</div>{:else if notChanged}<div
      class="message quiet"
      role="status"
    >
      {NOT_CHANGED}
    </div>{/if}

  {#if asking}
    <div class="block ask" data-testid="live-ask">
      <h4 id="live-ask" tabindex="-1">{$_("live_access.question")}</h4>
      <p>{$_(cfg.enabled ? "live_access.question_on" : "live_access.question_off")}</p>
      <AppAccess place="live" askedBy="live-ask" />
      <div class="ask-buttons">
        {#if cfg.enabled}
          <button type="button" class="plain primary" disabled={mode === ""} onclick={() => endAsking(false)}>
            {$_("live_access.done")}
          </button>
        {:else}
          <button
            type="button"
            class="plain primary"
            disabled={saving || mode === "" || mode === "none"}
            onclick={() => void endAsking(true)}
          >
            {$_("live_access.turn_on")}
          </button>
          <button type="button" class="plain" onclick={() => endAsking(false)}>{$_("live_access.not_now")}</button>
        {/if}
      </div>
    </div>
  {/if}

  <div class="block">
    <span class="block-label" id="live-level">How readily it speaks</span>
    <div class="levels" role="radiogroup" aria-labelledby="live-level">
      {#each LEVELS as level (level.value)}
        <label class="level" class:selected={cfg.level === level.value}>
          <input
            type="radio"
            name="live-level"
            value={level.value}
            checked={cfg.level === level.value}
            onchange={() => save({ level: level.value })}
          />
          <span class="level-name">{level.label}</span>
          <span class="level-hint">{level.hint}</span>
        </label>
      {/each}
    </div>
  </div>

  <div class="block">
    <span class="block-label">Your timing</span>
    <label class="check">
      <input
        type="checkbox"
        checked={learnsTiming}
        onchange={(e) => save({ personal_timing: (e.currentTarget as HTMLInputElement).checked }, e)}
      />
      <span>
        Learn how long you pause in the middle of a sentence, so it waits for a real break instead of cutting in while
        you think. Risky commands still get flagged at the first short pause.
      </span>
    </label>
    {#if timing && learnsTiming}
      <div class="timing" data-testid="live-timing">
        <span>{timingSummary(timing)}</span>
        {#if timing.learned_from || timing.cut_offs}
          <button class="text-button" onclick={resetTiming}>Start over</button>
        {/if}
      </div>
    {/if}
  </div>

  <div class="block">
    <span class="block-label">What it may notice</span>
    <label class="check">
      <input
        type="checkbox"
        checked={cfg.read_focused_text}
        onchange={(e) => save({ read_focused_text: (e.currentTarget as HTMLInputElement).checked }, e)}
      />
      {#if mode === "only"}
        <span>{$_("live_access.field_only")}</span>
      {:else}
        <span>
          The text field you're typing in{readsFocusedText ? "" : " (not available on this system)"}. Never password
          fields, password managers, Heliox itself, or the apps listed below.
        </span>
      {/if}
    </label>
    {#if cfg.read_focused_text && reader?.message}
      <p class="reader-note">
        {reader.message}
        {#if reader.state === "needs_permission"}
          <button type="button" class="link" onclick={askPermission}>Ask macOS for access</button>
        {/if}
      </p>
    {/if}
    {#if cfg.read_focused_text && blindSpots.length}
      <div data-testid="live-blind-spots">
        {#each blindSpots as spot (spot.app)}
          <p class="reader-note">{spot.sentence}</p>
        {/each}
      </div>
    {/if}
    <label class="check">
      <input
        type="checkbox"
        checked={cfg.listen_to_speech}
        onchange={(e) => save({ listen_to_speech: (e.currentTarget as HTMLInputElement).checked }, e)}
      />
      <span>What you say to Heliox, so it can catch a wrong date before planning.</span>
    </label>
    {#if cfg.listen_to_speech}<p class="listening-note" data-testid="live-listening-note">{listeningNote}</p>{/if}
    <label class="check">
      <input
        type="checkbox"
        checked={cfg.ocr_fallback}
        onchange={(e) => save({ ocr_fallback: (e.currentTarget as HTMLInputElement).checked }, e)}
      />
      <span>Read the screen when no text field is readable (for errors only; uses more CPU).</span>
    </label>
    <label class="check">
      <input
        type="checkbox"
        checked={cfg.grounded_checks === true}
        onchange={(e) => save({ grounded_checks: (e.currentTarget as HTMLInputElement).checked }, e)}
      />
      <span>
        Check what you write against your own calendar, to-dos and reminders: a plan on top of a meeting, or the wrong
        day for something you have booked. Clashes and named events are checked by Heliox itself;
        {cfg.grounded_model || "qwen3.5:4b"} in Ollama, on this computer, helps with paraphrases if it is installed.
      </span>
    </label>
  </div>

  {#if !asking}
    <div class="block">
      <AppAccess place="live" />
    </div>
  {/if}

  <LiveShellCheck />

  {#if notNowHolds.length}
    <div class="block" data-testid="live-held-back">
      <span class="block-label">Held back after "Not now"</span>
      {#each notNowHolds as item (item.kind)}
        <div class="held-row">
          <span>{item.label} ({timeLeft(item.seconds_left)})</span>
          <button type="button" class="link" onclick={() => void undoHold(item.kind)}>Undo</button>
        </div>
      {/each}
    </div>
  {/if}

  {#if answers.length}
    <div class="block" data-testid="live-answers">
      <span class="block-label">What it raised lately, and your answers</span>
      <p class="answers-note">Of its last {answersOfLast} cards, by kind. Counts only; no text is kept.</p>
      {#each answers as item (item.kind)}
        <div class="answer-row">
          <span class="answer-kind">{item.label}</span>
          <span>{answerLine(item)}</span>
        </div>
      {/each}
    </div>
  {/if}

  {#if kinds.length}
    <div class="block">
      <span class="block-label">What it points out</span>
      <div class="kinds">
        {#each kinds as item (item.kind)}
          <label class="check">
            <input
              type="checkbox"
              checked={!(cfg.muted_kinds ?? []).includes(item.kind)}
              onchange={(e) => toggleKind(item.kind, (e.currentTarget as HTMLInputElement).checked)}
            />
            <span>{item.label}</span>
          </label>
        {/each}
      </div>
      {#if catches && catches.packs.length}
        <div class="packs" data-testid="live-catch-packs">
          <span>{catchSummary(catches)}</span>
          {#each catches.packs.filter((pack) => !pack.ok) as pack (pack.name + pack.problems.join())}
            <span class="held">Held back: {heldBack(pack)}</span>
          {/each}
        </div>
      {/if}
    </div>
  {/if}

  <p class="privacy">
    <span data-testid="live-text-goes">{whereTextGoes}</span>
    <span data-testid="live-keeps">
      Besides the record of what you let it read, four things are kept: which kinds of correction you found useful,
      which ones you said "not now" to, the names of apps it cannot see into, and how long your pauses last. None of
      them holds text you typed. Clear them in Your data.
    </span>
  </p>
</section>

<style>
  .live-panel {
    margin-top: 16px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-secondary);
    overflow: hidden;
  }

  .section-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 18px;
    padding: 16px 20px;
  }

  h3 {
    margin: 0 0 5px;
    font-size: var(--text-lg);
  }

  p {
    max-width: 72ch;
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    line-height: 1.5;
  }

  .answers-note {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .answer-row {
    display: grid;
    gap: 2px;
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .answer-kind {
    font-weight: 600;
    color: var(--text-primary);
  }

  .held-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    font-size: var(--text-sm);
    color: var(--text-primary);
  }

  .held-row .link {
    padding: 0;
    border: 0;
    color: var(--accent);
    background: none;
    font: inherit;
    text-decoration: underline;
    cursor: pointer;
  }

  .listening-note {
    padding-left: 26px;
    font-size: var(--text-xs);
  }

  .reader-note {
    padding-left: 26px;
  }

  .reader-note .link {
    padding: 0;
    border: 0;
    color: var(--accent);
    background: none;
    font: inherit;
    text-decoration: underline;
    cursor: pointer;
  }

  .message {
    padding: 10px 20px;
    border-top: 1px solid var(--border);
    color: var(--danger);
    background: var(--danger-bg);
    font-size: var(--text-sm);
  }

  .message.quiet {
    color: var(--text-secondary);
    background: var(--bg-tertiary);
  }

  .block {
    display: grid;
    gap: 8px;
    padding: 14px 20px;
    border-top: 1px solid var(--border);
  }

  .block-label {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-primary);
  }

  .ask {
    border-left: 3px solid var(--accent);
  }

  h4 {
    margin: 0;
    font-size: var(--text-md, var(--text-sm));
    color: var(--text-primary);
  }

  h4:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .ask-buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  .plain {
    height: 30px;
    padding: 0 12px;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-primary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    cursor: pointer;
  }

  .plain.primary {
    color: var(--on-accent);
    background: var(--accent);
    border-color: transparent;
  }

  .plain:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .plain:disabled {
    cursor: default;
    opacity: 0.6;
  }

  .levels {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 8px;
  }

  .level {
    display: grid;
    gap: 2px;
    padding: 9px 11px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    cursor: pointer;
    transition:
      border-color var(--dur-fast) ease,
      background var(--dur-fast) ease;
  }

  .level input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }

  .level:has(input:focus-visible) {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .level.selected {
    border-color: var(--accent-line);
    background: var(--accent-muted);
  }

  .level-name {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-primary);
  }

  .level-hint {
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .check {
    display: flex;
    align-items: flex-start;
    gap: 9px;
    font-size: var(--text-sm);
    line-height: 1.45;
    color: var(--text-secondary);
    cursor: pointer;
  }

  .check input {
    flex: none;
    margin-top: 2px;
    accent-color: var(--accent);
  }

  .timing {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 12px;
    padding-left: 25px;
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .text-button {
    padding: 0;
    border: none;
    background: none;
    color: var(--accent);
    font: inherit;
    font-weight: 600;
    cursor: pointer;
  }

  .text-button:hover {
    text-decoration: underline;
  }

  .text-button:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
    border-radius: 2px;
  }

  .packs {
    display: grid;
    gap: 3px;
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .packs .held {
    color: var(--text-tertiary, var(--text-secondary));
  }

  .kinds {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 6px 16px;
  }

  .privacy {
    padding: 12px 20px 16px;
    border-top: 1px solid var(--border);
    font-size: var(--text-xs);
  }

  .toggle {
    position: relative;
    flex-shrink: 0;
    width: 40px;
    height: 22px;
    border-radius: 11px;
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    cursor: pointer;
  }

  .toggle.active {
    background: var(--accent);
    color: var(--on-accent);
  }

  .toggle-knob {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: white;
    transition: transform var(--dur-fast) ease;
  }

  .toggle.active .toggle-knob {
    transform: translateX(18px);
  }

  .toggle:disabled {
    cursor: default;
    opacity: 0.6;
  }
</style>
