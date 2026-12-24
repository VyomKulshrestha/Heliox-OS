<script lang="ts">
  import type { PlanAction, PlanChecks as PlanChecksData } from "../stores/session";
  import PlanChecks, { criticRaised, findingsForStep } from "./PlanChecks.svelte";
  import ReviewPoll from "./ReviewPoll.svelte";
  import CostLine from "./CostLine.svelte";
  import { capText, parseCap, type PlanCost } from "../utils/costCap";
  import { reviewPoll, summarisePoll } from "../utils/reviewPoll";
  import { Shield, ShieldAlert, ShieldCheck, ShieldX, SlidersHorizontal } from "@lucide/svelte";
  import { describeAction } from "../utils/actionDetails";
  import { _ } from "svelte-i18n";
  import { onMount, tick, untrack } from "svelte";

  interface Props {
    actions: PlanAction[];
    /** `costCapUsd` is given only when the person changed this task's limit (null: no limit). */
    onconfirm: (approvedIndices: number[], costCapUsd?: number | null) => void;
    ondeny: () => void;
    /** Called on mount and on every toggle with the indices that are checked, so a gesture approves only these. */
    onselectionchange?: (approvedIndices: number[]) => void;
    reason?: string;
    /** What the person asked, from the daemon; shown above the steps so a step that does something else stands out. */
    request?: string;
    riskAssessment?: Record<string, unknown> | null;
    gnomon?: Record<string, unknown> | null;
    /** What the world model and Gnomon reported for this plan; the dialog covers the plan card that shows it. */
    checks?: PlanChecksData | null;
    /** What the task has cost and may cost, and its limit. */
    cost?: PlanCost | null;
    /** This is the question a task that reached its limit asks, with the limit the daemon offers. */
    costPause?: { offeredUsd: number } | null;
    submitting?: boolean;
    error?: string;
  }

  let {
    actions,
    onconfirm,
    ondeny,
    onselectionchange,
    reason = "",
    request = "",
    riskAssessment = null,
    gnomon = null,
    checks = null,
    cost = null,
    costPause = null,
    submitting = false,
    error = "",
  }: Props = $props();

  /** Key events this soon after mount are ignored, so typing carried over from the chat box cannot answer. */
  const KEY_GUARD_MS = 300;
  const titleId = $props.id();

  let dialogEl: HTMLDivElement | undefined = $state();
  let denyButton: HTMLButtonElement | undefined = $state();
  let mountedAt = Number.POSITIVE_INFINITY;
  // Keys whose keydown this dialog accepted; a keyup without one (a key held since before the dialog opened) is
  // swallowed so it cannot activate the focused button.
  const acceptedKeys = new Set<string>();

  /** A change of setting that takes a protection away; the daemon asks before it takes effect. */
  const isSettingChange = (action: PlanAction) => action.action_type === "setting_change";
  // A line the daemon wrote in words (a setting change, or text that would leave this computer): its target and
  // description, not an action type and its target.
  const isPlainLine = (action: PlanAction) =>
    isSettingChange(action) || ["send_off", "delete_data", "replace_data", "record_data"].includes(action.action_type);
  let settingsOnly = $derived(actions.length > 0 && actions.every(isSettingChange));
  let approveLabel = $derived(
    costPause ? $_("cost.go_on") : settingsOnly ? $_("confirm.setting_approve") : $_("confirm.approve"),
  );
  // For one setting the reason is that line's own description; it is said once, under the line.
  let reasonShown = $derived(
    reason && !(settingsOnly && actions.some((action) => action.description?.trim() === reason.trim())) ? reason : "",
  );

  // The limit for this task as typed; it starts at the one in force, or the one the question offers.
  const startingCap = untrack(() => capText(costPause ? costPause.offeredUsd : cost?.cap_usd));
  let cap = $state(startingCap);
  let capEntry = $derived(parseCap(cap));

  let approved = $state<boolean[]>([]);
  let anyApproved = $derived(approved.some((v) => v));

  // The safety review numbers plan steps from 1; `index` is the action's place in the plan.
  const planStep = (action: PlanAction, i: number) => (action.index ?? i) + 1;
  let stepFindings = $derived(actions.map((action, i) => findingsForStep(checks?.critic, planStep(action, i))));
  let stepsWithFindings = $derived(
    actions.map((action, i) => planStep(action, i)).filter((_step, i) => stepFindings[i].length > 0),
  );
  let criticWarns = $derived(criticRaised(checks?.critic));
  // The three reviewers' one-word answers: the strip above the rows, the header's shield and, when one stopped the
  // plan, which button is the strong one.
  let poll = $derived(reviewPoll({ checks, riskAssessment, gnomon }));
  let worst = $derived(summarisePoll(poll).worst);
  // The header's shield: the alert shield only when a reviewer flagged the plan or failed to run; the plain one when
  // none ran for a stated reason (a plan scored low risk, a reviewer switched off).
  let shield = $derived(worst === "did_not_run" ? (poll.some((cell) => cell.failed) ? "flagged" : "plain") : worst);

  // Only the middle scrolls; the footer with the buttons stays in view. `moreBelow` draws the hairline and fade that
  // say the rows continue under the footer.
  let scrollEl: HTMLDivElement | undefined = $state();
  let moreBelow = $state(false);

  function updateMoreBelow() {
    if (!scrollEl) return;
    moreBelow = scrollEl.scrollTop + scrollEl.clientHeight < scrollEl.scrollHeight - 1;
  }

  $effect(() => {
    const element = scrollEl;
    if (!element) return;
    updateMoreBelow();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateMoreBelow);
    observer.observe(element);
    for (const child of Array.from(element.children)) observer.observe(child);
    return () => observer.disconnect();
  });

  /** Plain words for the world model's source ids; an id not listed here is shown as it is. */
  const SOURCE_WORDS: Record<string, string> = {
    learned: "the learned risk model",
    learned_calibrated: "the learned risk model",
    rule: "built-in risk rules",
    structured_rules: "what each action is known to do",
    permission_tier: "the permission level",
    reversibility: "whether it can be undone",
    size_estimate: "measured file sizes",
    execution_history: "how past runs went",
    verified_online_transition: "checked past outcomes",
    risk_transition: "the risk model",
    ui_jepa: "the screen model",
    evaluation_error: "a failed assessment",
  };
  let predictionSourceIds = $derived(
    Array.isArray(riskAssessment?.prediction_sources) ? riskAssessment.prediction_sources.map(String) : [],
  );
  let predictionBasis = $derived(
    predictionSourceIds.length
      ? [...new Set(predictionSourceIds.map((id) => SOURCE_WORDS[id] ?? id))].join(", ")
      : "the world model",
  );

  $effect(() => {
    if (approved.length !== actions.length) {
      approved = actions.map(() => true);
    }
  });

  // Compared by value: `actions` comes from the session store, which the report itself updates, so reporting on
  // every store change would loop. The report runs only when the checked set really changes (and once on mount).
  const checkedKey = $derived(checkedIndices().join(","));
  $effect(() => {
    const key = checkedKey;
    untrack(() => onselectionchange?.(key ? key.split(",").map(Number) : []));
  });

  /** Input types that take no typed text; focus on one of them is not someone typing. */
  const NON_TEXT_INPUT_TYPES = new Set([
    "button",
    "checkbox",
    "color",
    "file",
    "hidden",
    "image",
    "radio",
    "range",
    "reset",
    "submit",
  ]);

  function isTextEntry(element: Element | null): boolean {
    if (element instanceof HTMLTextAreaElement) return true;
    if (element instanceof HTMLInputElement) return !NON_TEXT_INPUT_TYPES.has(element.type);
    return element instanceof HTMLElement && element.isContentEditable;
  }

  onMount(() => {
    mountedAt = performance.now();
    // Someone typing in a text field (the chat box) when the approval arrives would press a focused Deny with their
    // next Space or Enter, long after the 300 ms guard. Their focus goes to the dialog box instead, where no key
    // answers: Tab reaches the buttons and Escape still denies. Otherwise the initial focus is on Deny.
    const typing = isTextEntry(document.activeElement);
    // After the pending update, so a tab switch to Command made for this approval has shown the dialog first.
    void tick().then(() => (typing || isTextEntry(document.activeElement) ? dialogEl : denyButton)?.focus());
  });

  function checkedIndices(): number[] {
    return actions.map((a, i) => (approved[i] ? (a.index ?? i) : -1)).filter((i) => i !== -1);
  }

  function toggle(i: number) {
    if (submitting) return;
    approved[i] = !approved[i];
  }

  function handleConfirm() {
    if (submitting) return;
    if (!capEntry.ok) return;
    if (costPause || cap !== startingCap) onconfirm(checkedIndices(), capEntry.usd);
    else onconfirm(checkedIndices());
  }

  function handleDeny() {
    if (submitting) return;
    ondeny();
  }

  function swallow(event: KeyboardEvent) {
    event.preventDefault();
    event.stopPropagation();
  }

  function focusableElements(): HTMLElement[] {
    if (!dialogEl) return [];
    return Array.from(
      dialogEl.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
      ),
    );
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.repeat || performance.now() - mountedAt < KEY_GUARD_MS) {
      swallow(event);
      return;
    }
    acceptedKeys.add(event.key);
    if (event.key === "Escape") {
      swallow(event);
      handleDeny();
    } else if (event.key === "Tab") {
      const focusable = focusableElements();
      if (focusable.length === 0) {
        swallow(event);
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      // Focus on the dialog box itself (a click on its text) counts as outside the cycle of its controls.
      const inside = active instanceof HTMLElement && active !== dialogEl && Boolean(dialogEl?.contains(active));
      if (!inside || (event.shiftKey && active === first)) {
        swallow(event);
        (event.shiftKey ? last : first).focus();
      } else if (!event.shiftKey && active === last) {
        swallow(event);
        first.focus();
      }
    }
    // Enter and Space keep their native meaning: they press the focused button or toggle the focused checkbox.
  }

  function handleKeyup(event: KeyboardEvent) {
    if (!acceptedKeys.delete(event.key)) swallow(event);
  }
</script>

<div class="confirm-overlay">
  <div
    class="confirm-dialog"
    role="dialog"
    aria-modal="true"
    aria-labelledby={titleId}
    tabindex="-1"
    bind:this={dialogEl}
    onkeydowncapture={handleKeydown}
    onkeyupcapture={handleKeyup}
  >
    <div class="confirm-header">
      {#if settingsOnly}
        <span class="setting-icon"><SlidersHorizontal size={18} aria-hidden="true" /></span>
        <span id={titleId}>{$_("confirm.setting_title")}</span>
      {:else if costPause}
        <span class="setting-icon"><SlidersHorizontal size={18} aria-hidden="true" /></span>
        <span id={titleId}>{$_("cost.pause_title")}</span>
      {:else}
        <span class="review-icon {shield}" aria-hidden="true">
          {#if shield === "stopped"}
            <ShieldX size={18} />
          {:else if shield === "clear"}
            <ShieldCheck size={18} />
          {:else if shield === "plain"}
            <Shield size={18} />
          {:else}
            <ShieldAlert size={18} />
          {/if}
        </span>
        <span id={titleId}>{$_("confirm.title")}</span>
      {/if}
    </div>

    <div class="confirm-scroll" class:more-below={moreBelow} bind:this={scrollEl} onscroll={updateMoreBelow}>
      {#if costPause}
        <p class="confirm-body">{reason}</p>
        {#each actions as action}
          {#if action.description}<p class="confirm-reason">{action.description}</p>{/if}
        {/each}
        <CostLine
          cost={{ task_id: "", line: $_("cost.pause_body"), details: [], can_cap: true, cap_usd: null }}
          bind:cap
          editable
          disabled={submitting}
        />
      {:else}
        <p class="confirm-body">
          {settingsOnly ? $_("confirm.setting_body") : $_("confirm.body")}
        </p>

        {#if !settingsOnly}
          <ReviewPoll cells={poll} />
        {/if}

        {#if riskAssessment}
          <div class="world-model-warning" role="alert">
            <strong>
              World model interruption ·
              {Math.round(Number(riskAssessment.world_model_score ?? 0) * 100)}% predicted risk
            </strong>
            <span>{reason}</span>
            <small title={predictionSourceIds.length ? `Sources: ${predictionSourceIds.join(", ")}` : undefined}>
              Based on: {predictionBasis}
            </small>
          </div>
        {/if}

        {#if reasonShown && !riskAssessment}
          <p class="confirm-reason">{reasonShown}</p>
        {/if}

        {#if gnomon && gnomon.escalate}
          <div class="gnomon-review" role="note">
            <strong>Gnomon review</strong>
            {#each Array.isArray(gnomon.reasons) ? gnomon.reasons : [] as line}
              <span>{line}</span>
            {/each}
            <small>Advisory: Gnomon can ask for approval but never grants it.</small>
          </div>
        {/if}

        <!-- Lines the blocks above already show are left out; for a direct request Gnomon's reasons are in the reason. -->
        <PlanChecks
          {checks}
          hideWorldModel={Boolean(riskAssessment)}
          hideGnomon={Boolean(gnomon?.escalate || checks?.gnomon?.escalate)}
          stepsShownElsewhere={stepsWithFindings}
          compact
          hideNotRun
        />

        {#if request.trim()}
          <p class="confirm-request">{$_("confirm.you_asked", { values: { request: request.trim() } })}</p>
        {/if}

        <ul class="confirm-list">
          {#each actions as action, i}
            <li>
              <div class="confirm-row">
                <label class="confirm-checkbox">
                  <input
                    type="checkbox"
                    checked={approved[i]}
                    disabled={submitting}
                    aria-describedby={stepFindings[i]?.length ? `${titleId}-review-${i}` : undefined}
                    onchange={() => toggle(i)}
                  />
                </label>
                {#if isPlainLine(action)}
                  <span class="setting-target">{action.target}</span>
                {:else if action.says}
                  <span class="step-says">{action.says}</span>
                {:else}
                  <strong>{action.action_type}</strong> on
                  <code>{action.target}</code>
                {/if}
                {#if action.requires_root}
                  <span class="root-tag">{$_("tier.root")}</span>
                {/if}
                {#if action.destructive}
                  <span class="destructive-tag">{$_("tier.destructive")}</span>
                {/if}
                {#if action.irreversible}
                  <span class="irreversible-tag">{$_("tier.irreversible")}</span>
                {/if}
                {#if action.undo?.kind === "undoable"}
                  <span class="undo-tag can-undo" title={action.undo.reason}>{$_("undo.badge_undoable")}</span>
                {:else if action.undo?.kind === "not_undoable"}
                  <span class="undo-tag" title={action.undo.reason}>{$_("undo.badge_not_undoable")}</span>
                {/if}
                {#if action.says && !isPlainLine(action)}
                  <!-- The step as Heliox will run it, under the sentence: its action type and its full target. -->
                  <span class="step-raw"><strong>{action.action_type}</strong> on <code>{action.target}</code></span>
                {/if}
              </div>
              {#if isPlainLine(action) && action.description}
                <p class="setting-description">{action.description}</p>
              {/if}
              {#if stepFindings[i]?.length}
                <ul class="step-review" class:warns={criticWarns} id={`${titleId}-review-${i}`}>
                  {#each stepFindings[i] as finding, j (j)}
                    <li>
                      <ShieldAlert size={12} aria-hidden="true" />
                      <span><span class="step-review-name">Safety review:</span> {finding.text}</span>
                    </li>
                  {/each}
                </ul>
              {/if}
              {#each isPlainLine(action) ? [] : describeAction(action) as detail (detail.label)}
                <div class="action-detail">
                  <span class="detail-label">{detail.label}</span>
                  {#if detail.code}<pre>{detail.value}</pre>{:else}<span class="detail-value">{detail.value}</span>{/if}
                </div>
              {/each}
            </li>
          {/each}
        </ul>
        {#if cost}
          <CostLine {cost} bind:cap editable disabled={submitting} />
        {/if}
      {/if}
    </div>

    <div class="confirm-footer" class:divided={moreBelow}>
      {#if error}
        <p class="confirm-error" role="alert">{error}</p>
      {/if}

      <div class="confirm-actions" class:stopped={!settingsOnly && !costPause && worst === "stopped"}>
        <button
          class="btn-deny"
          title={costPause ? $_("cost.stop") : $_("confirm.deny")}
          disabled={submitting}
          bind:this={denyButton}
          onclick={handleDeny}
        >
          {costPause ? $_("cost.stop") : $_("confirm.deny")}
        </button>
        <button
          class="btn-confirm"
          title={approveLabel}
          disabled={!anyApproved || submitting || !capEntry.ok}
          onclick={handleConfirm}
        >
          {submitting ? $_("confirm.submitting") : approveLabel}
        </button>
      </div>
    </div>
  </div>
</div>

<style>
  .confirm-overlay {
    position: absolute;
    inset: 0;
    background: rgba(0, 0, 0, 0.6);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: 100;
    padding: 24px;
  }

  .confirm-dialog {
    animation: dialog-in var(--dur) var(--ease-out) both;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    max-width: 560px;
    max-height: min(100%, calc(100vh - 48px));
    display: flex;
    flex-direction: column;
    overflow: hidden;
    width: 100%;
    box-shadow: var(--shadow);
  }

  .confirm-header {
    flex: none;
    padding: 24px 24px 0;
  }

  .confirm-scroll {
    flex: 0 1 auto;
    min-height: 0;
    overflow-y: auto;
    padding: 0 24px;
  }

  /* The rows continue under the footer: fade the last visible line out (alpha only, no new colour). */
  .confirm-scroll.more-below {
    mask-image: linear-gradient(to bottom, black calc(100% - 24px), transparent);
  }

  .confirm-footer {
    flex: none;
    padding: 12px 24px 24px;
    border-top: 1px solid transparent;
  }

  .confirm-footer.divided {
    border-top-color: var(--border);
  }

  .confirm-header {
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 16px;
    font-weight: 600;
    margin-bottom: 12px;
  }

  .review-icon {
    display: inline-flex;
    color: var(--warning);
  }

  .review-icon.clear {
    color: var(--success);
  }

  .review-icon.stopped {
    color: var(--danger);
  }

  .review-icon.plain {
    color: var(--text-muted);
  }

  @keyframes dialog-in {
    from {
      opacity: 0;
      transform: translateY(8px);
    }
    to {
      opacity: 1;
      transform: none;
    }
  }

  .setting-icon {
    display: inline-flex;
    color: var(--accent);
  }

  .setting-target {
    font-weight: 600;
    overflow-wrap: anywhere;
  }

  .setting-description {
    margin: 4px 0 0 23px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-secondary);
  }

  .confirm-body {
    font-size: 13px;
    color: var(--text-secondary);
    margin-bottom: 14px;
    line-height: 1.5;
  }

  .confirm-list {
    list-style: none;
    padding: 0;
    margin-bottom: 8px;
  }

  .confirm-list li {
    padding: 8px 12px;
    background: var(--bg-tertiary);
    border-radius: var(--radius-sm);
    margin-bottom: 6px;
    font-size: 13px;
  }

  .confirm-row {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }

  /* The row's main line: what the step will do, in the daemon's words. */
  .step-says {
    font-weight: 600;
    line-height: 1.45;
    overflow-wrap: anywhere;
  }

  /* Under it, muted: the action type and its target as they will run. Its own line, lined up with the sentence. */
  .step-raw {
    flex: 1 0 100%;
    padding-left: 23px;
    font-size: 11px;
    color: var(--text-muted);
    overflow-wrap: anywhere;
  }

  .step-raw strong {
    font-weight: 500;
  }

  .confirm-list .step-raw code {
    font-size: 11px;
    color: var(--text-secondary);
  }

  .action-detail {
    display: grid;
    gap: 3px;
    margin-top: 8px;
  }

  .detail-label {
    color: var(--text-muted);
    font-size: 10px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }

  .detail-value {
    overflow-wrap: anywhere;
  }

  .action-detail pre {
    max-height: 180px;
    margin: 0;
    overflow: auto;
    padding: 8px;
    border-radius: var(--radius-sm);
    background: var(--bg-primary);
    font: 11px/1.45 var(--font-mono);
    white-space: pre-wrap;
    word-break: break-word;
  }

  .confirm-list code {
    font-family: var(--font-mono);
    font-size: 12px;
    color: var(--accent);
  }

  /* One pill shape for every tag; the colour says what it is. A tint is laid over the dialog's own surface, not the
     row's, so the text keeps 4.5:1 in both themes. */
  .root-tag,
  .destructive-tag,
  .irreversible-tag,
  .undo-tag {
    font-size: var(--text-xs);
    font-weight: 600;
    padding: 1px 7px;
    border: 1px solid;
    border-radius: var(--radius-pill);
  }

  .root-tag,
  .irreversible-tag {
    background: linear-gradient(var(--danger-bg), var(--danger-bg)) var(--bg-secondary);
    border-color: var(--danger);
    color: var(--danger);
  }

  .destructive-tag {
    background: linear-gradient(var(--warning-bg), var(--warning-bg)) var(--bg-secondary);
    border-color: color-mix(in srgb, var(--warning) 45%, transparent);
    color: var(--warning);
  }

  /* "Can't undo": the fact to know before approving, in amber on no fill. */
  .undo-tag {
    background: transparent;
    border-color: color-mix(in srgb, var(--warning) 45%, transparent);
    color: var(--warning);
  }

  .undo-tag.can-undo {
    background: linear-gradient(var(--success-bg), var(--success-bg)) var(--bg-secondary);
    border-color: color-mix(in srgb, var(--success) 35%, transparent);
    color: var(--success);
  }

  .step-review {
    display: grid;
    gap: 4px;
    margin: 8px 0 0;
    padding: 0;
    list-style: none;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-secondary);
  }

  .step-review li {
    display: flex;
    align-items: flex-start;
    gap: 6px;
    padding: 0;
    margin: 0;
    background: none;
    font-size: inherit;
    overflow-wrap: anywhere;
  }

  .step-review :global(svg) {
    flex: none;
    margin-top: 2px;
    color: var(--text-muted);
  }

  .step-review.warns :global(svg),
  .step-review.warns .step-review-name {
    color: var(--warning);
  }

  .step-review-name {
    font-weight: 600;
  }

  .confirm-checkbox {
    display: flex;
    align-items: center;
    margin-right: 2px;
  }

  .confirm-checkbox input {
    width: 15px;
    height: 15px;
    accent-color: var(--accent);
    cursor: pointer;
  }

  .confirm-actions {
    display: flex;
    justify-content: flex-end;
    gap: 10px;
  }

  .confirm-error {
    margin: 0 0 12px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    background: var(--danger-bg);
    color: var(--danger);
    font-size: 12px;
    line-height: 1.4;
  }

  /* The reviewers' reasons, under the strip: a quiet note with a rule in the verdict's colour, no tinted box. */
  .world-model-warning {
    display: flex;
    flex-direction: column;
    gap: 5px;
    margin: 0 0 14px;
    padding: 2px 0 2px 12px;
    color: var(--danger);
    border-left: var(--rule) solid var(--danger);
    font-size: 12px;
    line-height: 1.4;
  }

  .confirm-request {
    margin: 0 0 10px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-secondary);
    overflow-wrap: anywhere;
  }

  .confirm-reason {
    margin: 0 0 14px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-primary);
  }

  .confirm-dialog :global(.plan-checks) {
    margin-bottom: 14px;
  }

  .gnomon-review {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin: 0 0 14px;
    padding: 2px 0 2px 12px;
    border-left: var(--rule) solid var(--warning);
    font-size: 12px;
    line-height: 1.4;
  }

  .gnomon-review strong {
    color: var(--warning);
  }

  .gnomon-review small {
    color: var(--text-muted);
  }

  .world-model-warning span {
    color: var(--text-primary);
  }

  .world-model-warning small {
    color: var(--text-muted);
  }

  .btn-deny,
  .btn-confirm {
    height: 36px;
    padding: 0 18px;
    font-size: 13px;
    border-radius: var(--radius-sm);
  }

  .btn-deny {
    font-weight: 500;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
    transition:
      background var(--dur-fast) ease,
      color var(--dur-fast) ease;
  }

  .btn-deny:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  .btn-confirm {
    font-weight: 600;
    color: var(--on-accent);
    background: var(--accent);
    transition: background var(--dur-fast) ease;
  }

  .btn-confirm:hover {
    background: var(--accent-hover);
    color: var(--on-accent);
  }

  .btn-confirm:disabled {
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    cursor: not-allowed;
  }

  /* A reviewer stopped this plan: Deny is the strong button and Approve the quiet one. Same labels, same order. */
  .stopped .btn-deny {
    font-weight: 600;
    color: var(--on-accent);
    background: var(--accent);
  }

  .stopped .btn-deny:hover {
    background: var(--accent-hover);
    color: var(--on-accent);
  }

  .stopped .btn-confirm:not(:disabled) {
    font-weight: 500;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
  }

  .stopped .btn-confirm:not(:disabled):hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  @media (prefers-reduced-motion: reduce) {
    .confirm-dialog {
      animation: none;
    }
  }
</style>
