<script lang="ts">
  /**
   * User Manual Supervision settings -- the single biggest privacy-surface
   * toggle in this app. `enabled` (screen/OCR-based cognitive coaching +
   * risk warnings) and `keyboardMouseHookEnabled` (a global keyboard/mouse
   * hook) are deliberately separate toggles, mirroring
   * SupervisionConfig's own enabled/keyboard_mouse_hook_enabled split.
   * The hook toggle stays disabled until the user checks a one-time
   * "I understand" box in this session -- this checkbox is local UI state
   * only, never persisted, so it re-appears next time Settings is opened.
   */
  import { onMount } from "svelte";
  import { _ } from "svelte-i18n";
  import { call, requireOkResult } from "../api/daemon";
  import { NOT_CHANGED, changedFields, isCancelled, onConfigChange } from "../api/configSync";

  let enabled = $state(false);
  let keyboardMouseHookEnabled = $state(false);
  let cognitiveCoachingEnabled = $state(true);
  let riskPatternDetectionEnabled = $state(true);
  let hookHealthy = $state(false);
  let hookWaits = $state(false); // no choice of apps lets Heliox read by itself, so the hook is not installed
  let screenReading = $state<{ available: boolean; reason: string; retry_in_seconds: number | null }>({
    available: true,
    reason: "",
    retry_in_seconds: null,
  });
  let loading = $state(true);
  let statusAvailable = $state(false);
  let saving = $state(false);
  let saved = $state(false);
  let error = $state("");
  let hookWarningUnderstood = $state(false);
  let restartNotice = $state("");
  // Turning watching on asks in Heliox's own dialog; a no there leaves everything as it was, without an error.
  let notChanged = $state(false);
  // What the daemon last reported; a save sends only the toggles changed here.
  let savedValues = $state<Record<string, unknown> | null>(null);

  function formValues(): Record<string, unknown> {
    return {
      enabled,
      keyboard_mouse_hook_enabled: keyboardMouseHookEnabled,
      cognitive_coaching_enabled: cognitiveCoachingEnabled,
      risk_pattern_detection_enabled: riskPatternDetectionEnabled,
    };
  }

  const dirty = $derived(savedValues !== null && Object.keys(changedFields(savedValues, formValues())).length > 0);

  onMount(() => {
    void loadStatus();
    return onConfigChange({ methods: ["supervision_config_update", "live_set"], sections: ["live"] }, () => {
      if (!dirty && !saving) void loadStatus();
    });
  });

  async function loadStatus() {
    try {
      const result = (await call("supervision_status")) as {
        status?: string;
        message?: string;
        error?: string;
        enabled: boolean;
        keyboard_mouse_hook_enabled: boolean;
        cognitive_coaching_enabled: boolean;
        risk_pattern_detection_enabled: boolean;
        hook_healthy: boolean;
        hook_waits_for_choice?: boolean;
        screen_reading?: { available: boolean; reason: string; retry_in_seconds: number | null };
      };
      requireOkResult(result, "Supervision status is unavailable.");
      enabled = result.enabled ?? false;
      keyboardMouseHookEnabled = result.keyboard_mouse_hook_enabled ?? false;
      cognitiveCoachingEnabled = result.cognitive_coaching_enabled ?? true;
      riskPatternDetectionEnabled = result.risk_pattern_detection_enabled ?? true;
      hookHealthy = result.hook_healthy ?? false;
      hookWaits = result.hook_waits_for_choice ?? false;
      screenReading = result.screen_reading ?? { available: true, reason: "", retry_in_seconds: null };
      savedValues = formValues();
      statusAvailable = true;
      error = "";
    } catch (cause) {
      statusAvailable = false;
      error = cause instanceof Error ? cause.message : String(cause);
    } finally {
      loading = false;
    }
  }

  async function save() {
    saving = true;
    saved = false;
    error = "";
    restartNotice = "";
    notChanged = false;
    try {
      const values = formValues();
      const reply = (await call(
        "supervision_config_update",
        savedValues ? changedFields(savedValues, values) : values,
      )) as {
        status?: string;
        message?: string;
        hook_healthy?: boolean;
        hook_waits_for_choice?: boolean;
        restart_required?: boolean;
      };
      if (isCancelled(reply)) {
        if (savedValues) {
          enabled = Boolean(savedValues.enabled);
          keyboardMouseHookEnabled = Boolean(savedValues.keyboard_mouse_hook_enabled);
          cognitiveCoachingEnabled = Boolean(savedValues.cognitive_coaching_enabled);
          riskPatternDetectionEnabled = Boolean(savedValues.risk_pattern_detection_enabled);
        }
        notChanged = true;
        return;
      }
      const result = requireOkResult(reply, "Supervision settings were not saved");
      hookHealthy = result.hook_healthy ?? false;
      hookWaits = result.hook_waits_for_choice ?? false;
      savedValues = values;
      if (result.restart_required) restartNotice = "Saved. Restart Heliox for the new timing to take effect.";
      saved = true;
      setTimeout(() => (saved = false), 2500);
    } catch (cause) {
      error = cause instanceof Error ? cause.message : String(cause);
    } finally {
      saving = false;
    }
  }

  const retryMinutes = $derived(Math.max(1, Math.round((screenReading.retry_in_seconds ?? 60) / 60)));

  const pausedMessage = $derived(
    `Screen checks are paused: Heliox can't read the screen right now. ${screenReading.reason}. ` +
      `It will try again in about ${retryMinutes} ${retryMinutes === 1 ? "minute" : "minutes"}.`,
  );

  function toggleHook() {
    if (!keyboardMouseHookEnabled && !hookWarningUnderstood) return;
    keyboardMouseHookEnabled = !keyboardMouseHookEnabled;
  }
</script>

<div class="supervision-panel">
  <div class="supervision-header">
    <h3>{$_("settings.supervision")}</h3>
    <button
      class="toggle"
      class:active={enabled}
      onclick={() => (enabled = !enabled)}
      aria-label="Toggle User Manual Supervision"
      title="Toggle User Manual Supervision"
      disabled={loading || !statusAvailable}
    >
      <span class="toggle-knob"></span>
    </button>
  </div>

  <p class="supervision-warning">{$_("settings.supervision_warning")}</p>

  {#if loading}
    <div class="empty">Loading...</div>
  {:else}
    {#if restartNotice}
      <p class="panel-notice" role="status">{restartNotice}</p>
    {/if}
    {#if notChanged}
      <p class="panel-notice" role="status">{NOT_CHANGED}</p>
    {/if}
    {#if error}
      <p class="panel-error" role="alert">{error}</p>
    {/if}
    {#if enabled && !screenReading.available}
      <p class="supervision-hook-warning screen-reading-paused" role="status">
        {pausedMessage}
      </p>
    {/if}
    {#if enabled}
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.supervision_cognitive_coaching")}</span>
          <span class="setting-desc">{$_("settings.supervision_cognitive_coaching_desc")}</span>
        </div>
        <button
          class="toggle toggle-sm"
          class:active={cognitiveCoachingEnabled}
          onclick={() => (cognitiveCoachingEnabled = !cognitiveCoachingEnabled)}
          aria-label="Toggle cognitive coaching"
        >
          <span class="toggle-knob"></span>
        </button>
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">{$_("settings.supervision_risk_detection")}</span>
          <span class="setting-desc">{$_("settings.supervision_risk_detection_desc")}</span>
        </div>
        <button
          class="toggle toggle-sm"
          class:active={riskPatternDetectionEnabled}
          onclick={() => (riskPatternDetectionEnabled = !riskPatternDetectionEnabled)}
          aria-label="Toggle risk pattern detection"
        >
          <span class="toggle-knob"></span>
        </button>
      </div>

      <div class="supervision-hook-section">
        <p class="supervision-hook-warning">{$_("settings.supervision_hook_warning")}</p>

        {#if !keyboardMouseHookEnabled}
          <label class="hook-understood">
            <input type="checkbox" bind:checked={hookWarningUnderstood} />
            {$_("settings.supervision_hook_understood")}
          </label>
        {/if}

        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-label">{$_("settings.supervision_hook_enabled")}</span>
            <span class="setting-desc">{$_("settings.supervision_hook_enabled_desc")}</span>
          </div>
          <button
            class="toggle toggle-sm"
            class:active={keyboardMouseHookEnabled}
            disabled={!keyboardMouseHookEnabled && !hookWarningUnderstood}
            onclick={toggleHook}
            aria-label="Toggle keyboard/mouse hook"
          >
            <span class="toggle-knob"></span>
          </button>
        </div>

        {#if keyboardMouseHookEnabled}
          <p class="hook-status" class:hook-status-bad={!hookHealthy && !hookWaits}>
            {hookWaits
              ? $_("settings.supervision_hook_waits")
              : hookHealthy
                ? $_("settings.supervision_hook_healthy")
                : $_("settings.supervision_hook_unhealthy")}
          </p>
        {/if}
      </div>
    {/if}

    <div class="supervision-actions">
      <button class="btn-save" onclick={save} disabled={saving || !statusAvailable}>
        {saving ? "Saving..." : saved ? "✓ Saved" : $_("settings.save")}
      </button>
    </div>
  {/if}
</div>

<style>
  .supervision-panel {
    display: flex;
    flex-direction: column;
  }

  .supervision-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 14px;
    background: var(--bg-tertiary);
    border-bottom: 1px solid var(--border);
  }

  h3 {
    font-size: 14px;
    font-weight: 600;
    margin: 0;
  }

  .supervision-warning {
    margin: 10px 14px;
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

  .panel-notice {
    margin: 8px 0 0;
    color: var(--text-secondary);
    font-size: 12px;
  }

  .panel-error {
    margin: 10px 14px 0;
    padding: 8px 10px;
    color: var(--danger);
    font-size: 11px;
    background: color-mix(in srgb, var(--danger) 8%, transparent);
    border: 1px solid color-mix(in srgb, var(--danger) 35%, transparent);
    border-radius: var(--radius-sm);
  }

  .setting-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
  }

  .setting-info {
    display: flex;
    min-width: 0;
    flex-direction: column;
    gap: 2px;
  }

  .setting-label {
    font-size: 13px;
    font-weight: 500;
  }

  .setting-desc {
    font-size: 11px;
    color: var(--text-muted);
  }

  .toggle {
    position: relative;
    width: 40px;
    height: 22px;
    flex-shrink: 0;
    cursor: pointer;
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: 11px;
    transition: all 0.2s;
  }

  .toggle.active {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
  }

  .toggle:disabled {
    cursor: not-allowed;
    opacity: 0.45;
  }

  .toggle-knob {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 16px;
    height: 16px;
    background: white;
    border-radius: 50%;
    transition: transform 0.2s;
  }

  .toggle.active .toggle-knob {
    transform: translateX(18px);
  }

  .toggle-sm {
    transform: scale(0.8);
  }

  .supervision-hook-section {
    margin: 10px 14px 0;
    padding: 10px 12px;
    border: 1px solid var(--warning);
    border-radius: var(--radius-sm);
    background: color-mix(in srgb, var(--warning) 6%, transparent);
  }

  .supervision-hook-warning {
    margin: 0 0 8px 0;
    font-size: 11px;
    line-height: 1.5;
    color: var(--warning);
  }

  .screen-reading-paused {
    margin: 10px 14px 0;
  }

  .hook-understood {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 11px;
    color: var(--text-secondary);
    margin-bottom: 8px;
    cursor: pointer;
  }

  .hook-status {
    margin: 8px 0 0 0;
    font-size: 11px;
    color: var(--success);
  }

  .hook-status-bad {
    color: var(--danger);
  }

  .supervision-actions {
    display: flex;
    justify-content: flex-end;
    padding: 10px 14px 12px;
  }

  .btn-save {
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
    color: var(--on-accent);
    white-space: nowrap;
    background: var(--accent);
    border-radius: var(--radius-sm);
    transition: all 0.15s;
  }

  .btn-save:hover:not(:disabled) {
    background: var(--accent-hover);
    color: var(--on-accent);
  }

  .btn-save:disabled {
    cursor: not-allowed;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
  }
</style>
