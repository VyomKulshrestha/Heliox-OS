<script lang="ts">
  // The plan card's cost line. While the task runs, its limit can be set or cleared here.
  import { untrack } from "svelte";
  import { session } from "../stores/session";
  import { capText, type PlanCost } from "../utils/costCap";
  import CostLine from "./CostLine.svelte";

  let { cost, running }: { cost: PlanCost; running: boolean } = $props();
  let cap = $state(untrack(() => capText(cost.cap_usd)));
</script>

<CostLine {cost} bind:cap editable={running} onsetcap={(usd) => session.setTaskCostCap(cost.task_id, usd)} />
