/** Incremental MP3 playback, bounded replay cache, no duplicate synthesis. */
import type { VoiceTiming } from "./voice-timing";

export type VoiceAudio = Blob | ReadableStream<Uint8Array> | {
  stream: ReadableStream<Uint8Array>;
  onComplete: (blob: Blob) => void;
};
const MAX_AUDIO_BYTES = 4 * 1024 * 1024;
const MP3_MIME = "audio/mpeg";
const RATE = 0.90;
function abortError(): DOMException { return new DOMException("Playback cancelled", "AbortError"); }
function makeAudio(): HTMLAudioElement {
  const a = new Audio(); a.defaultPlaybackRate = RATE; a.playbackRate = RATE; a.preservesPitch = true; return a;
}
function disposeAudio(a: HTMLAudioElement, url: string) {
  a.pause(); a.removeAttribute("src"); a.load(); URL.revokeObjectURL(url);
}
function playBufferedAudio(blob: Blob, signal: AbortSignal, onPlaying?: () => void): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortError()); return; }
    const url = URL.createObjectURL(blob), audio = makeAudio();
    let settled = false;
    const finish = (error?: unknown) => {
      if (settled) return; settled = true;
      signal.removeEventListener("abort", abort);
      audio.onended = audio.onerror = audio.onplaying = null;
      disposeAudio(audio, url);
      if (error) reject(error); else resolve();
    };
    const abort = () => finish(abortError());
    signal.addEventListener("abort", abort, { once: true });
    audio.onplaying = () => onPlaying?.();
    audio.onended = () => finish();
    audio.onerror = () => finish(new Error("Could not play patient audio."));
    audio.src = url;
    void audio.play().catch(() => finish(new Error("Audio playback was blocked or failed.")));
  });
}
function waitEvent(target: EventTarget, event: string, signal: AbortSignal, action: () => void, ms: number): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortError()); return; }
    const finish = (error?: unknown) => {
      clearTimeout(timer);
      target.removeEventListener(event, success); target.removeEventListener("error", failed);
      signal.removeEventListener("abort", abort);
      if (error) reject(error); else resolve();
    };
    const success = () => finish();
    const failed = () => finish(new Error("Stream decoding failed."));
    const abort = () => finish(abortError());
    const timer = setTimeout(() => finish(new Error("Audio stream event timed out.")), ms);
    target.addEventListener(event, success, {once:true}); target.addEventListener("error", failed, {once:true});
    signal.addEventListener("abort", abort, {once:true});
    try { action(); } catch (error) { finish(error); }
  });
}
async function consume(stream: ReadableStream<Uint8Array>, signal: AbortSignal, incremental: boolean, timing?: VoiceTiming, onComplete?: (blob: Blob) => void): Promise<Blob> {
  signal.throwIfAborted();
  const reader = stream.getReader();
  const chunks: ArrayBuffer[] = [];
  let total = 0, started = false, heard = false, failed: Error | undefined, eof = false;
  let audio: HTMLAudioElement | undefined, media: MediaSource | undefined, buffer: SourceBuffer | undefined, url: string | undefined;
  let finishPlayback: (() => void) | undefined;
  const ended = new Promise<void>(resolve => { finishPlayback = resolve; });
  // Start reading as soon as the body is available, independently of MSE setup.
  let nextRead: Promise<ReadableStreamReadResult<Uint8Array>> | undefined = reader.read().then(item => {
    if (item.value?.byteLength) timing?.mark("first_audio_byte");
    return item;
  });
  void nextRead.catch(() => {});
  const stopMedia = () => {
    if (audio && url) {
      audio.onended = audio.onerror = audio.onplaying = null;
      disposeAudio(audio, url);
    }
    audio = undefined; media = undefined; buffer = undefined; url = undefined;
  };
  const onAbort = () => { void reader.cancel().catch(() => undefined); stopMedia(); finishPlayback?.(); };
  signal.addEventListener("abort", onAbort, {once:true});
  const mediaFailed = (cause: unknown) => {
    if (audio && audio.currentTime > 0) heard = true;
    failed = cause instanceof Error ? cause : new Error("Stream playback failed.");
    finishPlayback?.();
  };
  function startPlaying() {
    if (!audio || started) return;
    started = true;
    // Never wait for play() before reading and appending more MP3 frames.
    const a = audio;
    void a.play().catch(error => { if (audio === a) mediaFailed(error); });
  }
  function fallbackOrThrow(cause: unknown) {
    signal.throwIfAborted();
    if (heard || (audio && audio.currentTime > 0)) throw cause;
    timing?.mark("buffered_fallback"); stopMedia(); failed = undefined;
  }
  try {
    if (incremental && typeof MediaSource !== "undefined" && MediaSource.isTypeSupported(MP3_MIME)) {
      try {
        media = new MediaSource(); audio = makeAudio(); url = URL.createObjectURL(media);
        const a = audio, m = media, u = url;
        a.onplaying = () => { if (!heard) { heard = true; timing?.mark("playing"); } };
        a.onended = () => { if (!eof) mediaFailed(new Error("Audio ended before stream completion.")); else finishPlayback?.(); };
        a.onerror = () => mediaFailed(new Error("Could not decode patient audio."));
        await waitEvent(m, "sourceopen", signal, () => { a.src = u; }, 4000);
        buffer = m.addSourceBuffer(MP3_MIME);
      } catch (error) { fallbackOrThrow(error); }
    }
    while (true) {
      signal.throwIfAborted();
      if (failed) fallbackOrThrow(failed);
      const {done, value}: ReadableStreamReadResult<Uint8Array> = await (nextRead ?? reader.read());
      nextRead = undefined;
      signal.throwIfAborted();
      if (done) break;
      if (!value?.byteLength) continue;
      if (!total) timing?.mark("first_audio_byte");
      total += value.byteLength;
      if (total > MAX_AUDIO_BYTES) throw new Error("Patient audio response is too large.");
      const copy = new Uint8Array(value.byteLength); copy.set(value); chunks.push(copy.buffer);
      if (failed) fallbackOrThrow(failed);
      if (buffer) {
        try {
          const sb = buffer;
          await waitEvent(sb, "updateend", signal, () => sb.appendBuffer(copy.buffer), 6000);
          if (failed) throw failed;
          if (sb.buffered.length && sb.buffered.end(0) - sb.buffered.start(0) >= 0.25) startPlaying();
        } catch (error) { fallbackOrThrow(error); }
      }
    }
    if (!total) throw new Error("Empty patient audio response.");
    const blob = new Blob(chunks, {type:MP3_MIME});
    timing?.mark("download_complete");
    onComplete?.(blob);
    if (!incremental) return blob;
    if (failed) fallbackOrThrow(failed);
    if (media && audio) {
      try {
        eof = true;
        if (media.readyState !== "open") throw new Error("MediaSource closed early.");
        media.endOfStream(); startPlaying();
        const startupTimer = setTimeout(() => {
          if (!heard) mediaFailed(new Error("Stream playback did not start."));
        }, 5000);
        try { await ended; } finally { clearTimeout(startupTimer); }
        signal.throwIfAborted();
        if (failed) throw failed;
        return blob;
      } catch (error) { fallbackOrThrow(error); }
    }
    stopMedia();
    await playBufferedAudio(blob, signal, () => timing?.mark("playing"));
    return blob;
  } finally {
    signal.removeEventListener("abort", onAbort);
    void reader.cancel().catch(() => undefined); reader.releaseLock(); stopMedia();
  }
}
export async function collectVoiceAudio(stream: ReadableStream<Uint8Array>, signal: AbortSignal): Promise<Blob> {
  return consume(stream, signal, false);
}
export async function playVoiceAudio(source: VoiceAudio, signal: AbortSignal, timing?: VoiceTiming): Promise<void> {
  signal.throwIfAborted();
  const scope = new AbortController();
  const abort = () => scope.abort();
  signal.addEventListener("abort", abort, {once:true});
  const timer = setTimeout(abort, 180000);
  try {
    if (source instanceof Blob) {
      if (!source.size || source.size > MAX_AUDIO_BYTES) throw new Error("Invalid patient audio.");
      timing?.mark("replay");
      await playBufferedAudio(source, scope.signal, () => timing?.mark("replay_playing"));
    } else {
      const wrapped = "stream" in source ? source : null;
      await consume(wrapped ? wrapped.stream : source as ReadableStream<Uint8Array>, scope.signal, true, timing, wrapped?.onComplete);
    }
  } finally { clearTimeout(timer); signal.removeEventListener("abort", abort); }
}
