<script lang="ts">
  /**
   * Which apps Heliox may read by itself: "Every app except these", "Only these apps" or "None for now"
   * (`[live] app_mode`), with the list of the mode in force. Before a choice nothing is selected and nothing is read. One control, shown in the Live companion and in the activity timeline; each mode keeps
   * its own list. The daemon checks the choice on every read, and asks in its own dialog before a change lets Heliox
   * read more; without approval the radio goes back.
   */
  import { onMount } from "svelte";
  import { _ } from "svelte-i18n";
  import { call } from "../api/daemon";
  import { NOT_CHANGED, onConfigChange } from "../api/configSync";
  import { settings } from "../stores/settings";
  import { readingGoes } from "../utils/readingGoes";
  import ExcludedAppsList from "./ExcludedAppsList.svelte";

  type Access = {
    mode?: string;
    problem?: string;
    names_front_app?: boolean;
    reads_front_window_picture?: boolean;
    knows_windows?: boolean;
  };
  /** `askedBy` is the id of the question this answers, when the panel around it asks one (LiveCompanionPanel). */
  type Props = { place: "live" | "timeline"; askedBy?: string };
  let { place, askedBy = "" }: Props = $props();

  const PROBLEMS = ["settings_unreadable", "unknown_mode", "list_too_long", "list_unreadable"];
  const MODES = ["except", "only", "none"] as const;
  const group = `app-access-${Math.random().toString(36).slice(2, 8)}`;

  let access = $state<Access>({});
  let busy = $state(false);
  let message = $state("");
  let error = $state("");

  let saved = $derived($settings.live?.app_mode ?? "except");
  let picked = $state("");
  $effect(() => {
    picked = saved;
  });
  let goes = $derived(readingGoes($settings.model ?? {}, $settings.model_elsewhere ?? ""));
  // Which part of the screen the "Read the screen" option above covers here, said before it is turned on.
  let screenPart = $derived.by(() => {
    if (access.reads_front_window_picture === undefined || (saved !== "only" && saved !== "except")) return "";
    if (access.reads_front_window_picture) return "screen_front";
    if (saved === "only") return "screen_none";
    return access.knows_windows === false ? "screen_unknown" : "screen_clear";
  });
  let problem = $derived(PROBLEMS.includes(access.problem ?? "") ? access.problem : "");

  async function refresh() {
    try {
      const status = await call<{ status?: string; app_access?: Access }>("live_status", { check_names: true });
      access = status?.app_access ?? {};
    } catch {
      access = {}; // the daemon is away: the choice is still shown, without what only it can tell
    }
  }

  async function choose(mode: string) {
    busy = true;
    message = "";
    error = "";
    const result = await settings.updateSectionDetailed("live", { app_mode: mode });
    busy = false;
    if (result.ok) {
      await refresh();
      return;
    }
    picked = saved;
    if (result.cancelled) message = NOT_CHANGED;
    else error = result.message;
  }

  onMount(() => {
    void refresh();
    return onConfigChange({ methods: ["live_set", "voice"], sections: ["live", "timeline"] }, () => void refresh());
  });
</script>

<div class="access" data-testid={`app-access-${place}`}>
  {#if !askedBy}<span class="block-label" id={`${group}-label`}>{$_("live_access.group")}</span>{/if}
  {#if problem}<p class="problem" role="alert">{$_(`live_access.problem_${problem}`)}</p>{/if}
  {#if access.names_front_app === false}
    <p class="problem" id={`${group}-names`}>{$_("live_access.no_names")}</p>
  {/if}
  <div class="modes" role="radiogroup" aria-labelledby={askedBy || `${group}-label`}>
    {#each MODES as mode (mode)}
      <label class="mode" class:selected={picked === mode}>
        <input
          type="radio"
          name={group}
          value={mode}
          bind:group={picked}
          aria-disabled={busy}
          aria-describedby={access.names_front_app === false ? `${group}-${mode} ${group}-names` : `${group}-${mode}`}
          onchange={() => void choose(mode)}
        />
        <span class="mode-name">{$_(`live_access.${mode}`)}</span>
        <span class="mode-hint" id={`${group}-${mode}`}>{$_(`live_access.${mode}_hint`)}</span>
      </label>
    {/each}
  </div>
  {#if error}<p class="problem" role="alert">{error}</p>{:else if message}<p role="status">{message}</p>{/if}

  {#if saved === "" || saved === "none"}
    {#if saved === "none"}<p>{$_("live_access.none_chosen")}</p>{:else if !askedBy}<p>
        {$_("live_access.not_chosen")}
      </p>{/if}
    <p>{$_("live_access.without")}</p>
  {/if}
  {#if saved === "only" || saved === "except"}
    {#key saved}
      <ExcludedAppsList {place} kind={saved} onsaved={() => void refresh()} />
    {/key}
  {/if}
  {#if place === "live"}
    <p class="small">{$_("live_access.reading_is")} {$_("live_access.reading_never")}</p>
    <p class="small">{$_(`live_access.${goes.key}`, { values: { where: goes.where } })}</p>
    {#if screenPart}<p class="small">{$_(`live_access.${screenPart}`)}</p>{/if}
    <p class="small">{$_("live_access.covers")}</p>
    {#if saved === "only" || saved === "except"}
      <p class="small">{$_(`live_access.steps_${saved}`)}</p>
    {/if}
    {#if saved === "only" || saved === "none"}
      <p class="small">{$_("live_access.kept_names")}</p>
    {/if}
  {/if}
</div>

<style>
  .access {
    display: grid;
    gap: 8px;
  }

  .block-label {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-primary);
  }

  p {
    max-width: 72ch;
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    line-height: 1.5;
  }

  .small {
    font-size: var(--text-xs);
  }

  .problem {
    font-size: var(--text-xs);
    color: var(--danger);
  }

  .modes {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 8px;
  }

  .mode {
    position: relative;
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

  .mode input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }

  .mode:has(input:focus-visible) {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .mode.selected {
    border-color: var(--accent-line);
    background: var(--accent-muted);
  }

  .mode-name {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-primary);
  }

  .mode-hint {
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }
</style>
