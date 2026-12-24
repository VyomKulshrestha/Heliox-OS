<script lang="ts" module>
  /** The daemon's limits for `timeline.excluded_apps` (server.py `_handle_update_config`). */
  export const MAX_APPS = 50;
  export const MAX_NAME = 80;

  /**
   * How the daemon matches a listed name (pilot.live.focused_text_policy.excluded_name): trimmed, in any letter
   * case, without a trailing ".exe". Two names with the same key are the same entry.
   */
  export function appKey(name: string): string {
    return name
      .trim()
      .toLowerCase()
      .replace(/\.exe$/, "")
      .trim();
  }

  /** The Windows process that shows many different Store apps under one name (focused_text_policy.UNIDENTIFIED_APPS). */
  export const SHARED_FRAME = "applicationframehost";

  /** Why `name` cannot be added to `list`, or "" when it can. */
  export function addProblem(list: string[], name: string): string {
    const trimmed = name.trim();
    if (!appKey(trimmed)) return "Type an app's name first.";
    if (trimmed.length > MAX_NAME) return `An app name can be at most ${MAX_NAME} characters.`;
    const existing = list.find((item) => appKey(item) === appKey(trimmed));
    if (existing !== undefined) return `${existing} is already in the list.`;
    if (list.length >= MAX_APPS) return `The list holds up to ${MAX_APPS} apps. Remove one first.`;
    return "";
  }
</script>

<script lang="ts">
  /**
   * One list of apps, shown in the Live companion and in the activity timeline: the apps Heliox never reads
   * (`[timeline] excluded_apps`), or with `kind` "only" the only apps it may read (`[live] only_apps`). Saving goes
   * through the ordinary settings update; the daemon reads the list on every check. `place` picks the wording (what
   * the list means in that panel).
   */
  import { tick } from "svelte";
  import { _ } from "svelte-i18n";
  import { call } from "../api/daemon";
  import { settings } from "../stores/settings";
  import { NOT_CHANGED } from "../api/configSync";

  type Props = { place: "live" | "timeline"; kind?: "except" | "only"; onsaved?: () => void };
  let { place, kind = "except", onsaved }: Props = $props();

  let apps = $derived<string[]>(
    ((kind === "only" ? $settings.live?.only_apps : $settings.timeline?.excluded_apps) ?? []).map(String),
  );
  let title = $derived(kind === "only" ? $_("live_access.only_title") : "Apps Heliox never reads");
  let field = $state<HTMLInputElement | null>(null);
  let list = $state<HTMLUListElement | null>(null);
  let name = $state("");
  let message = $state("");
  let problem = $state("");
  let busy = $state(false);
  const fieldId = `excluded-app-${Math.random().toString(36).slice(2, 8)}`;

  async function saveList(next: string[], done: string): Promise<boolean> {
    busy = true;
    problem = "";
    message = "";
    const result =
      kind === "only"
        ? await settings.updateSectionDetailed("live", { only_apps: next })
        : await settings.updateSectionDetailed("timeline", { excluded_apps: next });
    busy = false;
    if (result.ok) {
      message = done;
      onsaved?.();
      return true;
    }
    if (result.cancelled) message = NOT_CHANGED;
    else problem = result.message;
    return false;
  }

  async function add(candidate: string): Promise<boolean> {
    const why = addProblem(apps, candidate);
    if (why) {
      message = "";
      problem = why;
      return false;
    }
    const trimmed = candidate.trim();
    if (kind === "only" && appKey(trimmed) === SHARED_FRAME) {
      message = "";
      problem = $_("live_access.shared_frame");
      return false;
    }
    const done =
      kind === "only"
        ? $_("live_access.only_added", { values: { app: trimmed } })
        : `Added ${trimmed}. Heliox stops reading it at its next look.`;
    return saveList([...apps, trimmed], done);
  }

  async function addTyped(event: SubmitEvent) {
    event.preventDefault();
    if (await add(name)) name = "";
    await tick();
    field?.focus();
  }

  async function addFront() {
    problem = "";
    message = "";
    try {
      const status = await call<{ status: string; last_app?: string }>("live_status", { front: true });
      const front = typeof status.last_app === "string" ? status.last_app.trim() : "";
      if (status.status !== "ok" || !front) {
        problem =
          "Heliox has not seen another app in front yet. Use the app for a moment, then come back and try again.";
        return;
      }
      await add(front);
    } catch {
      problem = "Couldn't ask the daemon which app was in front. Is it running?";
    }
  }

  /** Takes one app off; the keyboard goes to the button that took its place, or to the name field after the last. */
  async function remove(app: string, index: number) {
    const done = kind === "only" ? $_("live_access.only_removed", { values: { app } }) : `Removed ${app}.`;
    await saveList(
      apps.filter((item) => item !== app),
      done,
    );
    await tick();
    const buttons = list?.querySelectorAll("button") ?? [];
    (buttons[Math.min(index, buttons.length - 1)] ?? field)?.focus();
  }
</script>

<div class="excluded" data-testid={`${kind === "only" ? "only" : "excluded"}-apps-${place}`}>
  <span class="block-label">{title}</span>
  {#if kind === "only"}
    <p>{$_(place === "live" ? "live_access.only_live" : "live_access.only_timeline")}</p>
    <p class="always">
      {$_(place === "live" ? "live_access.only_always" : "live_access.only_always_timeline")}
    </p>
  {:else if place === "live"}
    <p>
      Heliox never reads these apps. While one is in front, Live does not read its text fields or the screen, and the
      activity timeline does not record it.
    </p>
    <p class="always">
      Password fields, password managers and Heliox's own window are never read, whatever the list holds.
    </p>
  {:else}
    <p>
      Windows of these apps are never recorded, and Live never reads them. It is the same list as in the Live companion
      settings.
    </p>
    <p class="always">Private browsing windows and password managers are never recorded, whatever the list holds.</p>
  {/if}

  {#if apps.length}
    <ul aria-label={title} bind:this={list}>
      {#each apps as app, index (index)}
        <li>
          <span class="app">{app}</span>
          <button type="button" disabled={busy} onclick={() => remove(app, index)} aria-label={`Remove ${app}`}
            >Remove</button
          >
        </li>
      {/each}
    </ul>
  {:else}
    <p class="empty">{kind === "only" ? $_("live_access.only_empty") : "No apps listed."}</p>
  {/if}

  <form class="add" onsubmit={addTyped}>
    <label class="visually-hidden" for={fieldId}>App name</label>
    <input
      id={fieldId}
      bind:this={field}
      type="text"
      bind:value={name}
      maxlength={MAX_NAME}
      placeholder="App name, such as Slack"
      autocomplete="off"
      spellcheck="false"
    />
    <button type="submit" disabled={busy}>Add app</button>
    {#if place === "live"}
      <button type="button" disabled={busy} onclick={addFront}>Add the app in front</button>
    {/if}
  </form>
  {#if kind === "only"}
    <p class="hint">{$_("live_access.only_hint_names")}</p>
  {:else}
    <p class="hint">
      A name leaves out every window whose app name or title contains it, in any letter case, so keep names specific. On
      Windows, "slack" and "slack.exe" are the same; on macOS and Linux, use the app's name as the system shows it, such
      as Notes or gnome-text-editor. Up to 50 apps.
    </p>
  {/if}
  {#if problem}
    <p class="problem" role="alert">{problem}</p>
  {:else if message}
    <p class="done" role="status">{message}</p>
  {/if}
</div>

<style>
  .excluded {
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

  .always,
  .hint,
  .empty {
    font-size: var(--text-xs);
  }

  .hint {
    color: var(--text-muted, var(--text-secondary));
  }

  ul {
    display: grid;
    gap: 4px;
    margin: 0;
    padding: 0;
    list-style: none;
  }

  li {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    min-height: 30px;
    padding: 0 4px 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-primary);
  }

  .app {
    overflow: hidden;
    font-size: var(--text-sm);
    color: var(--text-primary);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .add {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  input[type="text"] {
    flex: 1;
    min-width: 160px;
    height: 30px;
    padding: 0 8px;
    font-size: var(--text-sm);
    color: var(--text-primary);
    background: var(--bg-primary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  input[type="text"]:focus-visible,
  button:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  button {
    height: 28px;
    padding: 0 10px;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-primary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    cursor: pointer;
  }

  .add button {
    height: 30px;
  }

  button:hover:not(:disabled) {
    background: var(--bg-hover);
  }

  button:disabled {
    cursor: default;
    opacity: 0.6;
  }

  li button {
    height: 24px;
    color: var(--text-secondary);
    background: transparent;
    border-color: transparent;
  }

  .problem {
    font-size: var(--text-xs);
    color: var(--danger);
  }

  .done {
    font-size: var(--text-xs);
  }

  .visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }
</style>
