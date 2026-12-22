<script lang="ts" module>
  import { criticRaised as raisedByCritic, findingsForStep as findingsBesideStep } from "../utils/reviewPoll";

  /** Whether the safety review's concerns should look like a warning (only WARN and BLOCK, or a failed review). */
  export const criticRaised = raisedByCritic;

  /** The concerns the confirm dialog shows under plan step `step` (1-based); process notes stay in the row. */
  export const findingsForStep = findingsBesideStep;
</script>

<script lang="ts">
  import { ShieldAlert, ShieldCheck, ShieldOff } from "@lucide/svelte";
  import type { CriticFinding, PlanChecks } from "../stores/session";
  import { criticLine, gnomonLine, worldModelLine } from "../utils/reviewPoll";

  interface Props {
    checks?: PlanChecks | null;
    /** The confirm dialog already shows the world model's interruption. */
    hideWorldModel?: boolean;
    /** The confirm dialog already shows Gnomon's reasons; its notes still show here. */
    hideGnomon?: boolean;
    /** Plan steps (1-based) whose safety-review concerns the confirm dialog shows next to the step. */
    stepsShownElsewhere?: number[];
    /** The confirm dialog: one line per check, with concerns and notes behind one closed "Show details". */
    compact?: boolean;
    /** The confirm dialog: a reviewer that did not run is said by the reviewers' strip, so its line is left out;
     * a review that failed to run keeps its line, which asks the person to check each step. */
    hideNotRun?: boolean;
  }

  let {
    checks = null,
    hideWorldModel = false,
    hideGnomon = false,
    stepsShownElsewhere = [],
    compact = false,
    hideNotRun = false,
  }: Props = $props();

  const kept = <T extends { ran: boolean; raised: boolean }>(line: T | null): T | null =>
    line && hideNotRun && !line.ran && !line.raised ? null : line;

  /** Concerns listed before "Show more"; the rest, and every process note, wait behind it. */
  const SHORT_LIST = 2;
  const listId = $props.id();
  const notesId = `${listId}-gnomon`;
  const detailsId = `${listId}-details`;

  /** "Step 3: ..." unless the critic already opened with the step. */
  function findingText(finding: CriticFinding): string {
    if (finding.step === null || /^\s*step\s+\d+\b/i.test(finding.text)) return finding.text;
    return `Step ${finding.step}: ${finding.text}`;
  }

  let showMore = $state(false);
  let showMoreNotes = $state(false);
  let showDetails = $state(false);
  let worldModel = $derived(kept(!hideWorldModel && checks?.worldModel ? worldModelLine(checks.worldModel) : null));
  let gnomon = $derived(kept(checks?.gnomon ? gnomonLine(checks.gnomon, hideGnomon) : null));
  let critic = $derived(kept(checks?.critic ? criticLine(checks.critic, stepsShownElsewhere) : null));
  // Plan card: the first concerns and notes show, the rest wait behind their own "Show more".
  let criticShown = $derived(critic ? critic.listed.slice(0, SHORT_LIST) : []);
  let criticMore = $derived(critic ? [...critic.listed.slice(SHORT_LIST), ...critic.notes] : []);
  let notesShown = $derived(gnomon ? gnomon.notes.slice(0, SHORT_LIST) : []);
  let notesMore = $derived(gnomon ? gnomon.notes.slice(SHORT_LIST) : []);
  // Dialog: every concern not under its step and every Gnomon note sit behind one closed control.
  let detailCount = $derived((critic ? critic.listed.length + critic.notes.length : 0) + (gnomon?.notes.length ?? 0));
</script>

{#snippet concern(finding: CriticFinding)}
  <li class:minor={finding.severity === "low"}>
    {#if finding.severity === "low"}<span class="minor-label">Minor:</span>{/if}
    {findingText(finding)}
  </li>
{/snippet}

{#if worldModel || gnomon || critic}
  <div class="plan-checks" role="group" aria-label="Checked before running">
    {#if critic}
      <div class="check" class:raised={critic.raised}>
        <span class="check-icon" aria-hidden="true">
          {#if !critic.ran}<ShieldOff size={13} />{:else if critic.raised}<ShieldAlert size={13} />{:else}<ShieldCheck
              size={13}
            />{/if}
        </span>
        <div class="check-body">
          <p><span class="check-name">Safety review:</span> {critic.text}</p>
          {#if !compact}
            {#if criticShown.length || (showMore && criticMore.length)}
              <ul class="findings" id={listId} aria-label="Safety review concerns">
                {#each criticShown as finding, i (i)}
                  {@render concern(finding)}
                {/each}
                {#if showMore}
                  {#each criticMore as finding, i (i)}
                    {@render concern(finding)}
                  {/each}
                {/if}
              </ul>
            {/if}
            {#if critic.elsewhere}
              <p class="check-rule">Some concerns are shown with the steps they are about.</p>
            {/if}
            {#if criticMore.length}
              <button
                type="button"
                class="more"
                aria-expanded={showMore}
                aria-controls={listId}
                onclick={() => (showMore = !showMore)}
              >
                {showMore ? "Show fewer" : `Show ${criticMore.length} more`}
              </button>
            {/if}
          {/if}
        </div>
      </div>
    {/if}
    {#if worldModel}
      <p class="check" class:raised={worldModel.raised}>
        <span class="check-icon" aria-hidden="true">
          {#if worldModel.raised}<ShieldAlert size={13} />{:else if worldModel.ran}<ShieldCheck
              size={13}
            />{:else}<ShieldOff size={13} />{/if}
        </span>
        <span><span class="check-name">World model:</span> {worldModel.text}</span>
      </p>
    {/if}
    {#if gnomon}
      <div class="check" class:raised={gnomon.raised}>
        <span class="check-icon" aria-hidden="true">
          {#if gnomon.raised}<ShieldAlert size={13} />{:else if gnomon.ran}<ShieldCheck size={13} />{:else}<ShieldOff
              size={13}
            />{/if}
        </span>
        <div class="check-body">
          <p>
            <span class="check-name">Gnomon:</span>
            {gnomon.text}
            <span class="check-rule">It can ask for approval, never grant it.</span>
          </p>
          {#if !compact && notesShown.length}
            <ul class="findings notes" id={notesId} aria-label="Gnomon notes">
              {#each notesShown as note, i (i)}
                <li>{note}</li>
              {/each}
              {#if showMoreNotes}
                {#each notesMore as note, i (i)}
                  <li>{note}</li>
                {/each}
              {/if}
            </ul>
          {/if}
          {#if !compact && notesMore.length}
            <button
              type="button"
              class="more"
              aria-expanded={showMoreNotes}
              aria-controls={notesId}
              onclick={() => (showMoreNotes = !showMoreNotes)}
            >
              {showMoreNotes ? "Show fewer" : `Show ${notesMore.length} more`}
            </button>
          {/if}
        </div>
      </div>
    {/if}
    {#if compact && detailCount}
      <button
        type="button"
        class="more details-toggle"
        aria-expanded={showDetails}
        aria-controls={detailsId}
        onclick={() => (showDetails = !showDetails)}
      >
        {showDetails ? "Hide details" : "Show details"}
      </button>
      {#if showDetails}
        <div class="details" id={detailsId}>
          {#if critic && (critic.listed.length || critic.notes.length)}
            <ul class="findings" aria-label="Safety review concerns">
              {#each [...critic.listed, ...critic.notes] as finding, i (i)}
                {@render concern(finding)}
              {/each}
            </ul>
          {/if}
          {#if gnomon?.notes.length}
            <ul class="findings notes" aria-label="Gnomon notes">
              {#each gnomon.notes as note, i (i)}
                <li>{note}</li>
              {/each}
            </ul>
          {/if}
        </div>
      {/if}
    {/if}
  </div>
{/if}

<style>
  .plan-checks {
    display: grid;
    gap: 2px;
    padding-top: 6px;
    border-top: 1px solid var(--border);
  }

  .check {
    display: flex;
    align-items: flex-start;
    gap: 6px;
    max-width: 90ch;
    font-size: var(--text-xs);
    line-height: 1.45;
    color: var(--text-secondary);
  }

  .check-icon {
    display: inline-grid;
    flex: none;
    place-items: center;
    margin-top: 2px;
    color: var(--text-muted);
  }

  .check-name {
    font-weight: 600;
  }

  .check-rule {
    color: var(--text-muted);
  }

  .check-body {
    display: grid;
    gap: 2px;
    min-width: 0;
  }

  .findings {
    display: grid;
    gap: 2px;
    margin: 0;
    padding-left: 16px;
    overflow-wrap: anywhere;
  }

  .check.raised .findings {
    color: var(--text-secondary);
  }

  .findings.notes {
    color: var(--text-secondary);
  }

  .findings .minor {
    color: var(--text-muted);
  }

  .minor-label {
    font-weight: 600;
  }

  .more {
    justify-self: start;
    padding: 0;
    font-size: var(--text-xs);
    color: var(--accent);
    background: none;
    text-decoration: underline;
    text-underline-offset: 2px;
  }

  .details {
    display: grid;
    gap: 4px;
    padding-left: 19px;
    font-size: var(--text-xs);
    line-height: 1.45;
  }

  .details-toggle {
    margin-left: 19px;
  }

  .more:hover {
    color: var(--accent-hover);
  }

  .check.raised {
    color: var(--warning);
  }

  .check.raised .check-icon {
    color: var(--warning);
  }
</style>
