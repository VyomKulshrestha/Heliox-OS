<script lang="ts">
  import { onMount } from "svelte";
  import { call, requireOkResult, type DaemonStatusResult } from "../api/daemon";
  import { NOT_CHANGED, changedFields, isCancelled, onConfigChange } from "../api/configSync";

  type SourceProfile = {
    max_tier: Record<string, number>;
    deny_action_types: string[];
    allow_root: boolean;
    // Denied by Heliox itself for this source whatever is saved; shown, never editable (pilot/security/gateway.py).
    fixed_deny_action_types?: string[];
  };

  const TIER_NAMES = ["READ_ONLY", "USER_WRITE", "SYSTEM_MODIFY", "DESTRUCTIVE", "ROOT_CRITICAL"];
  // The gateway treats a family a profile leaves unset as READ_ONLY (pilot/security/gateway.py),
  // so the editor shows that rather than a wider ceiling the daemon is not applying.
  const READ_ONLY = 0;
  const FAMILIES = ["shell", "browsing", "system_control", "other"];
  const PROFILE_ORDER = [
    "interactive",
    "autonomous",
    "web_agent",
    "voice",
    "phone",
    "gesture",
    "self_healing",
    // One profile per AgentOrchestrator specialist role -- see
    // docs/SECURITY_DESIGN.md's "Capability-scoped multi-agent orchestration" section.
    "system_agent",
    "code_agent",
    "comm_agent",
    "forensics_agent",
    "ssh_agent",
    "monitor_agent",
    "rss_agent",
    "calendar_agent",
    "semantic_search_agent",
  ];

  // Why a profile's fixed denials are fixed, said under them; the background profiles share the default.
  const FIXED_NOTES: Record<string, string> = {
    phone:
      "A request from a paired phone never runs these: they read this computer's screen, clipboard, environment " +
      "or command lines, call the desktop bus or schedule system tasks. No setting here lifts them.",
  };
  const FIXED_NOTE =
    "A job nobody started never runs these: they read the screen, the clipboard or secrets, or run commands that " +
    "nothing isolates. No setting here lifts them.";

  let profiles = $state<Record<string, SourceProfile>>({});
  // The policy as the daemon last reported or accepted it; edits are measured against this.
  let savedProfiles = $state.raw<Record<string, SourceProfile>>({});
  let loading = $state(true);
  let savingProfile = $state<string | null>(null);
  let savedProfile = $state<string | null>(null);
  // The profile whose widening the person did not approve; it went back to the saved policy.
  let unchangedProfile = $state<string | null>(null);
  let error = $state("");

  onMount(() => {
    void loadPolicy();
    // Another window, a voice command or a reset can change the policy. Pick that up, but never
    // over edits the person has not saved yet.
    return onConfigChange({ methods: ["gateway_policy_update"] }, () => {
      if (!hasUnsavedChanges()) void loadPolicy(true);
    });
  });

  function withAllFamilies(profile: SourceProfile): SourceProfile {
    const maxTier: Record<string, number> = Object.fromEntries(FAMILIES.map((family) => [family, READ_ONLY]));
    return {
      ...profile,
      max_tier: { ...maxTier, ...(profile.max_tier ?? {}) },
      deny_action_types: [...(profile.deny_action_types ?? [])],
      fixed_deny_action_types: [...(profile.fixed_deny_action_types ?? [])],
    };
  }

  async function loadPolicy(background = false) {
    error = "";
    try {
      const result = requireOkResult(
        (await call("gateway_policy_get")) as DaemonStatusResult & {
          profiles: Record<string, SourceProfile>;
        },
        "The daemon did not return the gateway policy.",
      );
      // An edit started while the reload was on its way wins over the reloaded copy.
      if (background && hasUnsavedChanges()) return;
      const loaded = Object.fromEntries(
        Object.entries(result.profiles ?? {}).map(([name, profile]) => [name, withAllFamilies(profile)]),
      );
      profiles = loaded;
      savedProfiles = $state.snapshot(profiles);
    } catch (cause) {
      error = cause instanceof Error ? cause.message : "Could not load the gateway policy.";
    } finally {
      loading = false;
    }
  }

  function orderedProfileNames(): string[] {
    const known = PROFILE_ORDER.filter((name) => name in profiles);
    const extra = Object.keys(profiles).filter((name) => !PROFILE_ORDER.includes(name));
    return [...known, ...extra];
  }

  /** Only what the person changed in this profile since the last load or save. */
  function profileChanges(name: string): Partial<SourceProfile> {
    const saved = savedProfiles[name];
    const next = $state.snapshot(profiles[name]);
    if (!saved) return next;
    const changes = changedFields(saved, next);
    // The daemon merges max_tier per family, so untouched families are left out as well.
    if (changes.max_tier) changes.max_tier = changedFields(saved.max_tier, next.max_tier) as Record<string, number>;
    return changes;
  }

  function hasChanges(name: string): boolean {
    return Object.keys(profileChanges(name)).length > 0;
  }

  function hasUnsavedChanges(): boolean {
    return Object.keys(profiles).some(hasChanges);
  }

  function updateTier(name: string, family: string, e: Event) {
    const tier = Number((e.target as HTMLSelectElement).value);
    unchangedProfile = null;
    profiles = { ...profiles, [name]: { ...profiles[name], max_tier: { ...profiles[name].max_tier, [family]: tier } } };
  }

  function toggleAllowRoot(name: string) {
    unchangedProfile = null;
    profiles = { ...profiles, [name]: { ...profiles[name], allow_root: !profiles[name].allow_root } };
  }

  async function saveProfile(name: string) {
    const sent = $state.snapshot(profiles[name]);
    const changes = profileChanges(name);
    if (Object.keys(changes).length === 0) return;
    savingProfile = name;
    savedProfile = null;
    unchangedProfile = null;
    error = "";
    try {
      // gateway_policy_update accepts any subset of max_tier/deny_action_types/allow_root and keeps
      // the rest, so a change made elsewhere to another field is not overwritten with stale values.
      const result = (await call("gateway_policy_update", { profile: name, ...changes })) as DaemonStatusResult;
      // A wider ceiling waits for the person's approval in the daemon's dialog; without it nothing changed.
      if (isCancelled(result)) {
        const saved = savedProfiles[name];
        if (saved) profiles = { ...profiles, [name]: withAllFamilies(structuredClone(saved)) };
        unchangedProfile = name;
        return;
      }
      requireOkResult(result, "The daemon did not save the gateway policy.");
      savedProfiles = { ...savedProfiles, [name]: sent };
      savedProfile = name;
      setTimeout(() => {
        if (savedProfile === name) savedProfile = null;
      }, 2500);
    } catch (cause) {
      error = cause instanceof Error ? cause.message : "Could not save the gateway policy.";
    } finally {
      savingProfile = null;
    }
  }
</script>

<div class="policy-editor">
  <div class="policy-header">
    <h2>Agent Gateway Policy</h2>
    <span class="count">{orderedProfileNames().length} source profiles</span>
  </div>

  <p class="policy-note">
    Each source (interactive, autonomous background jobs, the web agent, voice, gesture) has an enforced ceiling per
    action family. A per-task override supplied by a caller (e.g. an autonomous job) can only narrow this floor further
    — it can never widen it, no matter what it requests.
  </p>

  {#if loading}
    <div class="empty">Loading...</div>
  {:else}
    {#if error}<div class="error" role="alert">{error}</div>{/if}
    <div class="profile-list">
      {#each orderedProfileNames() as name}
        {@const profile = profiles[name]}
        <div class="profile-card">
          <div class="profile-card-header">
            <strong class="profile-name">{name}</strong>
            <button
              class="btn-save"
              onclick={() => saveProfile(name)}
              disabled={savingProfile === name || !hasChanges(name)}
            >
              {savingProfile === name ? "Saving..." : savedProfile === name ? "✓ Saved" : "Save"}
            </button>
          </div>
          {#if unchangedProfile === name}
            <p class="not-changed" role="status">{NOT_CHANGED}</p>
          {/if}

          <div class="family-grid">
            {#each FAMILIES as family}
              <div class="family-row">
                <span class="family-label">{family}</span>
                <select
                  class="input-sm"
                  value={profile.max_tier[family] ?? READ_ONLY}
                  onchange={(e) => updateTier(name, family, e)}
                  aria-label={`${family} ceiling for ${name}`}
                >
                  {#each TIER_NAMES as tierName, tierValue}
                    <option value={tierValue}>{tierName}</option>
                  {/each}
                </select>
              </div>
            {/each}
          </div>

          <div class="setting-row">
            <span class="setting-desc">Allow root/Tier-4 actions</span>
            <button
              class="toggle"
              class:active={profile.allow_root}
              onclick={() => toggleAllowRoot(name)}
              aria-label={`Toggle root access for ${name}`}
              title={`Toggle root access for ${name}`}
            >
              <span class="toggle-knob"></span>
            </button>
          </div>

          {#if profile.deny_action_types.length > 0}
            <div class="deny-list">
              <span class="deny-label">Always denied:</span>
              {#each profile.deny_action_types as actionType}
                <code class="deny-tag">{actionType}</code>
              {/each}
            </div>
          {/if}
          {#if (profile.fixed_deny_action_types ?? []).length > 0}
            <div class="deny-list fixed" aria-label={`Fixed denials for ${name}`}>
              <span class="deny-label">Fixed by Heliox:</span>
              {#each profile.fixed_deny_action_types ?? [] as actionType}
                <code class="deny-tag">{actionType}</code>
              {/each}
            </div>
            <p class="fixed-note">{FIXED_NOTES[name] ?? FIXED_NOTE}</p>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .policy-editor {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }

  .policy-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  h2 {
    font-size: 14px;
    font-weight: 600;
  }

  .count {
    font-size: 12px;
    color: var(--text-muted);
  }

  .policy-note {
    margin: 0;
    padding: 10px 12px;
    font-size: 11px;
    line-height: 1.4;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
    border-radius: var(--radius-sm);
  }

  .empty {
    padding: 20px;
    text-align: center;
    color: var(--text-muted);
    font-size: 13px;
  }

  .not-changed {
    margin: 0;
    font-size: 11px;
    color: var(--text-secondary);
  }

  .error {
    margin-bottom: 10px;
    padding: 8px 10px;
    color: var(--danger);
    font-size: 11px;
    background: color-mix(in srgb, var(--danger) 8%, transparent);
    border: 1px solid color-mix(in srgb, var(--danger) 35%, transparent);
    border-radius: var(--radius-sm);
  }

  .profile-list {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }

  .profile-card {
    padding: 12px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  .profile-card-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 8px;
  }

  .profile-name {
    font-size: 13px;
    text-transform: capitalize;
  }

  .family-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 8px;
    margin-bottom: 8px;
  }

  .family-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }

  .family-label {
    font-size: 11px;
    color: var(--text-secondary);
    text-transform: capitalize;
  }

  /* The tier selects stay the browser's own: Settings' shared 80 px input would cut "SYSTEM_MODIFY". */
  .family-row .input-sm {
    width: revert;
    padding: revert;
    font-size: revert;
    color: inherit;
    background: revert;
    border: revert;
    border-radius: revert;
    text-align: revert;
  }

  .deny-list {
    margin-top: 8px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }

  .deny-label {
    font-size: 11px;
    color: var(--text-muted);
  }

  .fixed-note {
    margin: 4px 0 0;
    font-size: 11px;
    color: var(--text-muted);
  }

  .deny-tag {
    font-family: var(--font-mono);
    font-size: 10px;
    padding: 1px 6px;
    border-radius: 8px;
    background: var(--danger-bg);
    color: var(--danger);
  }
</style>
