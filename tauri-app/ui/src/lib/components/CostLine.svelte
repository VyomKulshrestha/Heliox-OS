<script lang="ts">
  // One line about model charges on the plan and approval cards: what was spent, what earlier tasks like this cost
  // (the basis is one click away) and, where calls are charged in dollars, a limit for this one task.
  import { _ } from "svelte-i18n";
  import { parseCap, usdText, type PlanCost } from "../utils/costCap";

  interface Props {
    cost: PlanCost;
    /** The limit as typed. The approval card reads it when the person approves. */
    cap?: string;
    /** Given on the plan card of a running task: sets the limit now; answers "" or why it was refused. */
    onsetcap?: (usd: number | null) => Promise<string>;
    /** Whether the limit can be changed here. */
    editable?: boolean;
    disabled?: boolean;
  }

  let { cost, cap = $bindable(""), onsetcap, editable = false, disabled = false }: Props = $props();

  const uid = $props.id();
  let open = $state(false);
  let saving = $state(false);
  let note = $state("");
  let entry = $derived(parseCap(cap));

  async function save(event: SubmitEvent) {
    event.preventDefault();
    if (!onsetcap || saving || !entry.ok) return;
    saving = true;
    const usd = entry.usd;
    const refused = await onsetcap(usd);
    saving = false;
    note = refused || (usd ? $_("cost.limit_set", { values: { amount: usdText(usd) } }) : $_("cost.limit_cleared"));
  }
</script>

<div class="cost" data-testid="plan-cost">
  <p class="cost-line">
    {cost.line}
    {#if cost.details.length}
      <button
        class="cost-more"
        type="button"
        aria-expanded={open}
        aria-controls={`${uid}-why`}
        onclick={() => (open = !open)}
      >
        {$_("cost.basis")}
      </button>
    {/if}
  </p>
  {#if cost.details.length}
    <ul id={`${uid}-why`} class="cost-details" hidden={!open}>
      {#each cost.details as detail (detail)}<li>{detail}</li>{/each}
    </ul>
  {/if}
  {#if cost.can_cap && editable}
    {#snippet field()}
      <label for={`${uid}-cap`}>{$_("cost.limit_label")}</label>
      <input
        id={`${uid}-cap`}
        type="text"
        inputmode="decimal"
        autocomplete="off"
        placeholder={$_("cost.no_limit")}
        aria-invalid={!entry.ok}
        aria-describedby={`${uid}-note`}
        disabled={disabled || saving}
        bind:value={cap}
        oninput={() => (note = "")}
      />
    {/snippet}
    {#if onsetcap}
      <form class="cost-cap" onsubmit={save}>
        {@render field()}
        <button class="cost-set" type="submit" disabled={saving || !entry.ok}>{$_("cost.set_limit")}</button>
      </form>
    {:else}
      <div class="cost-cap">{@render field()}</div>
    {/if}
    <p id={`${uid}-note`} class="cost-note" role="status">{entry.ok ? note : $_("cost.limit_invalid")}</p>
  {/if}
</div>

<style>
  .cost {
    display: grid;
    gap: 4px;
    margin-bottom: 8px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-secondary);
  }

  .cost-line {
    margin: 0;
    overflow-wrap: anywhere;
  }

  .cost-more {
    padding: 0;
    font: inherit;
    color: var(--accent);
    background: none;
    border: 0;
    text-decoration: underline;
    cursor: pointer;
  }

  .cost-details {
    margin: 0;
    padding-left: 18px;
    color: var(--text-muted);
  }

  .cost-cap {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }

  .cost-cap input {
    width: 88px;
    padding: 4px 8px;
    font-size: 12px;
    color: var(--text-primary);
    text-align: right;
    background: var(--bg-primary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  .cost-cap input[aria-invalid="true"] {
    border-color: var(--danger);
  }

  .cost-set {
    padding: 4px 10px;
    font-size: 12px;
    color: var(--text-secondary);
    background: var(--bg-tertiary);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
  }

  .cost-note {
    margin: 0;
  }

  .cost-note:empty {
    display: none;
  }
</style>
