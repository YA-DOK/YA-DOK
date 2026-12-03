/** One manual Scribe commit per VAD utterance. No token, audio or text is persisted. */
export class VoiceRequestError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

// A disconnected provider may already have billed streamed audio. Reusing
// that recording requires an explicit choice before issuing a batch request.
export const REVIEW_BATCH = Symbol("review-batch");
type TranscriptResult = string | null | typeof REVIEW_BATCH;

export type LiveTranscript = {
  push: (samples: Float32Array) => void;
  finish: () => Promise<TranscriptResult>; // null permits one automatic batch fallback
  close: () => void;
};

// The worklet emits exactly 20 ms of mono audio at its actual context rate.
// Integrate each target sample interval before decimating 44.1/48 kHz frames.
export function pcm16Frame(frame: Float32Array): Uint8Array {
  const output = new Uint8Array(640);
  const view = new DataView(output.buffer);
  const scale = frame.length / 320;
  for (let i = 0; i < 320; i++) {
    const left = i * scale, right = (i + 1) * scale;
    let sum = 0;
    for (let j = Math.floor(left); j < Math.ceil(right); j++) {
      const weight = Math.min(right, j + 1) - Math.max(left, j);
      sum += (Number.isFinite(frame[j]) ? frame[j] : 0) * weight;
    }
    const sample = Math.max(-1, Math.min(1, sum / scale));
    view.setInt16(2*i, Math.round(sample * (sample < 0 ? 32768 : 32767)), true);
  }
  return output;
}

export function openRealtime(
  issue: (signal: AbortSignal) => Promise<string>, signal: AbortSignal,
  partial: (text: string) => void, fatal: (cause: Error) => void,
  bilingual = false,
  diagnose?: (field: string, value: string) => void,
): LiveTranscript {
  const opening = new AbortController();
  let socket: WebSocket | undefined;
  let ready = false, sent = false, committed = false, closed = false;
  let frames: Uint8Array[] = [];
  let sentSamples = 0;
  let resolve!: (value: TranscriptResult) => void, reject!: (error: Error) => void;
  const result = new Promise<TranscriptResult>((ok, bad) => { resolve = ok; reject = bad; });
  // A socket can fail before VAD has finished.
  void result.catch(() => {});
  let timer = setTimeout(() => settle(null), 5000);

  function settle(value: TranscriptResult, error?: Error) {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    frames = [];
    signal.removeEventListener("abort", abort);
    opening.abort();
    if (socket) {
      socket.onmessage = socket.onclose = socket.onerror = null;
      socket.close();
    }
    if (error) reject(error); else resolve(value);
  }
  function abort() { settle(null, new DOMException("Voice stopped.", "AbortError")); }
  function stopWith(message: string) {
    const error = new Error(message);
    settle(null, error);
    fatal(error);
  }
  function disconnected() {
    if (closed) return;
    if (committed) stopWith("The final transcript was not confirmed. Start a new turn.");
    else settle(sent ? REVIEW_BATCH : null);
  }
  function send(count: number, commit: boolean) {
    const batch = frames.splice(0, count);
    const bytes = new Uint8Array(batch.length * 640);
    batch.forEach((frame, i) => bytes.set(frame, i * 640));
    if (!socket || socket.readyState !== WebSocket.OPEN || socket.bufferedAmount > 128 * 1024) {
      disconnected();
      return;
    }
    try {
      socket.send(JSON.stringify({message_type:"input_audio_chunk", audio_base_64:btoa(String.fromCharCode(...bytes)),
        sample_rate:16000, commit}));
      sent = true;
      sentSamples += bytes.length / 2;
      if (commit) diagnose?.("audio sent", `${sentSamples} samples at 16000 Hz, final chunk ${bytes.length / 2} samples`);
    } catch { disconnected(); }
  }
  function flush() {
    // Keep real audio for the final commit; send 100 ms chunks during capture.
    while (!closed && ready && frames.length > 5) send(5, false);
  }
  async function connect() {
    try {
      const token = await issue(opening.signal);
      if (closed) return;
      const params = new URLSearchParams({model_id:"scribe_v2_realtime", audio_format:"pcm_16000", commit_strategy:"manual", no_verbatim:"false"});
      if (bilingual) {
        params.set("model_id", "scribe_v3_live");
        params.set("multilang_mode", "true");
        for (const term of ["dry", "بلغم", "كحة", "fever", "حرارة"]) params.append("keyterms", term);
      } else {
        params.set("language_code", "ar");
        params.append("secondary_languages", "en");
      }
      if (diagnose) {
        diagnose("requested Scribe settings", JSON.stringify({
          model:params.get("model_id"), primary:params.get("language_code") ?? "auto",
          secondary:params.getAll("secondary_languages"), multilingual:bilingual, keyterms:params.getAll("keyterms"),
          format:params.get("audio_format"), commit:params.get("commit_strategy"), no_verbatim:false, transcript_edit:false,
        }));
      }
      params.set("token", token);
      socket = new WebSocket("wss://api.elevenlabs.io/v1/speech-to-text/realtime?" + params);
      socket.onerror = socket.onclose = disconnected;
      socket.onmessage = event => {
        if (closed) return;
        if (typeof event.data !== "string" || event.data.length > 16384) { disconnected(); return; }
        let msg;
        try { msg = JSON.parse(event.data); } catch { disconnected(); return; }
        switch (msg?.message_type) {
          case "session_started":
            if (ready) return;
            if (diagnose) {
              const cfg = msg.config && typeof msg.config === "object" ? msg.config : {};
              const model = ["scribe_v2_realtime", "scribe_v3_live"].includes(cfg.model_id) ? cfg.model_id : "unreported/unknown";
              const language = typeof cfg.language_code === "string" && /^[a-z]{2,3}$/.test(cfg.language_code) ? cfg.language_code : "auto/unreported";
              diagnose("provider handshake", JSON.stringify({model, language,
                sampleRate:Number.isFinite(cfg.sample_rate) ? cfg.sample_rate : "unreported",
                multilingual:typeof cfg.multilang_mode === "boolean" ? cfg.multilang_mode : "unreported",
                no_verbatim:typeof cfg.no_verbatim === "boolean" ? cfg.no_verbatim : "unreported",
                keytermCount:Array.isArray(cfg.keyterms) ? cfg.keyterms.length : "unreported",
                transcriptEdit:"transcript_edit" in cfg ? Boolean(cfg.transcript_edit) : "unreported",
              }));
            }
            if (msg.config?.transcript_edit || msg.config?.no_verbatim === true) {
              stopWith("Verbatim recognition is unavailable for this session.");
              return;
            }
            ready = true;
            clearTimeout(timer);
            timer = setTimeout(disconnected, 34000);
            flush();
            break;
          case "partial_transcript":
            if (typeof msg.text === "string") diagnose?.("last provider partial", msg.text.slice(0, 1000));
            if (!committed && typeof msg.text === "string") partial(msg.text.slice(0, 1000));
            break;
          case "committed_transcript":
            if (!committed) { disconnected(); return; }
            if (typeof msg.text !== "string" || !msg.text.trim()) stopWith("No speech recognized. Start voice again when ready.");
            else if (msg.text.trim().length > 1000) stopWith("Transcript is too long. Use a shorter question.");
            else {
              diagnose?.("provider committed text", msg.text.slice(0, 1002));
              settle(msg.text.trim());
            }
            break;
          case "insufficient_audio_activity":
            stopWith("No speech recognized. Start voice again when ready.");
            break;
          case "warning":
          case "edited_transcript":
          case "committed_transcript_with_timestamps":
            break;
          default: disconnected();
        }
      };
    } catch (cause) {
      if (closed) return;
      if (cause instanceof VoiceRequestError && cause.status < 500) {
        settle(null, cause);
        fatal(cause);
      } else disconnected();
    }
  }
  if (signal.aborted) abort();
  else { signal.addEventListener("abort", abort, {once:true}); void connect(); }

  return {
    push(frame) {
      if (closed || committed) return;
      if (frames.length >= 100) { disconnected(); return; }
      frames.push(pcm16Frame(frame));
      flush();
    },
    finish() {
      if (!closed && !committed) {
        // A late handshake must not turn a whole recording upload into "streaming".
        if (!sent) settle(null);
        else {
          committed = true;
          clearTimeout(timer);
          timer = setTimeout(disconnected, 5000);
          send(frames.length, true);
        }
      }
      return result;
    },
    close: abort,
  };
}
