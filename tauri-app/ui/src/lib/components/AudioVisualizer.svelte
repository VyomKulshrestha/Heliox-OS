<script lang="ts">
  import { onDestroy } from "svelte";
  import { acquireCurrentMicrophone } from "../utils/audioCapture";
  import { FrameLoop, pageVisible, reducedMotion } from "../utils/motion";
  import { voicePresence } from "../stores/presence";

  /**
   * AudioVisualizer: the microphone level while Heliox is listening, for the composer's presence line. It draws
   * nothing itself: it keeps one analyser on the microphone while `active`, reads the loudness of each frame and
   * writes it, smoothed, to the presence store. No frame runs while not listening, while the window is hidden, or
   * with reduced motion (the line then stays full width and still).
   */

  let { active = false }: { active: boolean } = $props();

  /** How fast the level rises to a louder frame and falls back after it, in milliseconds. */
  const ATTACK_MS = 60;
  const RELEASE_MS = 240;
  /** RMS of normal speech near the microphone is about 0.1 to 0.2 of full scale; this maps it to most of the line. */
  const FULL_SCALE_RMS = 0.25;

  let analyser: AnalyserNode | null = null;
  let audioCtx: AudioContext | null = null;
  let samples: Float32Array | null = null;
  let streamRef: MediaStream | null = null;
  let audioGeneration = 0;
  let level = 0;

  const loop = new FrameLoop((dt) => {
    if (!analyser || !samples) return false;
    analyser.getFloatTimeDomainData(samples as any);
    let sum = 0;
    for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
    const target = Math.min(1, Math.sqrt(sum / samples.length) / FULL_SCALE_RMS);
    const tau = target > level ? ATTACK_MS : RELEASE_MS;
    level += (target - level) * (1 - Math.exp(-dt / tau));
    voicePresence.setLevel(level);
    return true;
  });

  let wanted = $derived(active && $pageVisible && !$reducedMotion);

  async function startAudio() {
    const generation = ++audioGeneration;
    let stream: MediaStream | null = null;
    let context: AudioContext | null = null;
    try {
      stream = await acquireCurrentMicrophone(
        () => navigator.mediaDevices.getUserMedia({ audio: true }),
        () => generation === audioGeneration && wanted,
      );
      if (!stream) return;

      context = new AudioContext();
      const source = context.createMediaStreamSource(stream);
      const nextAnalyser = context.createAnalyser();
      nextAnalyser.fftSize = 512;
      source.connect(nextAnalyser);

      if (generation !== audioGeneration || !wanted) {
        stream.getTracks().forEach((track) => track.stop());
        void context.close();
        return;
      }

      streamRef = stream;
      audioCtx = context;
      analyser = nextAnalyser;
      samples = new Float32Array(nextAnalyser.fftSize);
      level = 0;
      loop.start();
    } catch (e) {
      stream?.getTracks().forEach((track) => track.stop());
      if (context && context.state !== "closed") void context.close();
      if (generation === audioGeneration && wanted) console.warn("Microphone level unavailable:", e);
    }
  }

  function stopAudio() {
    audioGeneration += 1;
    loop.stop();
    if (streamRef) {
      streamRef.getTracks().forEach((t) => t.stop());
      streamRef = null;
    }
    if (audioCtx) {
      void audioCtx.close();
      audioCtx = null;
    }
    analyser = null;
    samples = null;
    level = 0;
  }

  $effect(() => {
    if (wanted) void startAudio();
    else stopAudio();
    return () => stopAudio();
  });

  onDestroy(stopAudio);
</script>
