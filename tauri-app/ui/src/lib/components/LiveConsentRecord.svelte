<script lang="ts">
  /** What the person agreed Live may read, and when: the daemon's record as plain lines, newest first. */
  import { onMount } from "svelte";
  import { _, locale } from "svelte-i18n";
  import { call } from "../api/daemon";
  import { onConfigChange } from "../api/configSync";
  import { consentLine, type ConsentEntry } from "../utils/liveConsent";

  /** How many entries the panel around this counted: a change (a clear, a new entry) reads the record again. */
  let { count = 0 }: { count?: number } = $props();

  const FEW = 5;
  let entries = $state<ConsentEntry[]>([]);
  let total = $state(0);
  let failed = $state(false);
  let ready = $state(false);
  let all = $state(false);
  let shown = $derived(all ? entries : entries.slice(0, FEW));

  async function load() {
    try {
      const reply = await call<{ status?: string; entries?: ConsentEntry[]; total?: number }>("live_consent_record");
      failed = reply?.status !== "ok";
      entries = Array.isArray(reply?.entries) ? reply.entries : [];
      total = reply?.total ?? entries.length;
    } catch {
      failed = true;
    }
    ready = true;
  }

  $effect(() => {
    void count;
    void load();
  });
  onMount(() => onConfigChange({ methods: ["live_set", "voice"], sections: ["live", "timeline"] }, () => void load()));
</script>

{#if failed}
  <p role="alert">{$_("live_access.record_failed")}</p>
{:else if ready && !entries.length}
  <p>{$_("live_access.record_empty")}</p>
{:else if entries.length}
  <ul aria-label={$_("live_access.record_label")} data-testid="live-consent-record">
    {#each shown as entry, index (index)}
      <li>{consentLine(entry, $_, $locale ?? "en")}</li>
    {/each}
  </ul>
  {#if !all && entries.length > FEW}
    <button type="button" onclick={() => (all = true)}>
      {$_("live_access.record_all", { values: { count: entries.length } })}
    </button>
  {:else if all && total > entries.length}
    <p>{$_("live_access.record_more", { values: { count: total - entries.length } })}</p>
  {/if}
{/if}

<style>
  p,
  li {
    margin: 0;
    color: var(--text-secondary);
    font-size: 11px;
    line-height: 1.5;
  }
  ul {
    display: grid;
    gap: 4px;
    margin: 0;
    padding: 0 0 0 12px;
    border-left: 2px solid var(--border);
    list-style: none;
  }
  li {
    overflow-wrap: anywhere;
  }
  button {
    margin-top: 6px;
    padding: 4px 8px;
    border: 1px solid var(--border);
    border-radius: 7px;
    background: var(--bg-primary);
    color: var(--text-primary);
    font-size: 11px;
    cursor: pointer;
  }
</style>
