<script lang="ts">
  // Settings, at the end of Voice & Speech: shown only while speech recognition is stopped, listening or not.
  import { onDestroy, onMount } from "svelte";
  import { call, offNotification, onNotification } from "../api/daemon";
  import RecogniserStopped, { stoppedRecogniser, type StoppedRecogniser } from "./RecogniserStopped.svelte";

  let stopped = $state<StoppedRecogniser | null>(null);

  const follow = (method: string, params: unknown) => {
    if (method !== "voice_status") return;
    const status = (params as { status?: string } | null)?.status;
    if (status === "recogniser_stopped") stopped = stoppedRecogniser(params);
    else if (status === "hearing_ready") stopped = null;
  };

  onMount(() => {
    onNotification(follow);
    void (async () => {
      try {
        const stats = (await call("voice_listener_stats")) as { recogniser?: { stopped?: boolean } } | null;
        if (stats?.recogniser?.stopped === true) stopped = stoppedRecogniser(stats.recogniser);
      } catch {
        // An older daemon, or none: nothing to show.
      }
    })();
  });
  onDestroy(() => offNotification(follow));
</script>

{#if stopped}
  <div class="setting-row">
    <div class="setting-info">
      <span class="setting-label">Speech recognition</span>
      <RecogniserStopped {stopped} />
    </div>
  </div>
{/if}
