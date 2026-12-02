import {VoiceConversation} from "./voice-conversation";
import {startVoiceCapture} from "./voice-capture";
import {openRealtime} from "./voice-realtime";
import {playVoiceAudio} from "./voice-playback";
import {VoiceTiming} from "./voice-timing";

// A real loopback WebSocket substitutes for Scribe. No external host is contacted.
const NativeSocket = window.WebSocket;
window.WebSocket = class extends NativeSocket {
  constructor(url) {
    const target = new URL(url);
    if (target.hostname !== "api.elevenlabs.io") throw Error("Unexpected socket");
    if (target.searchParams.get("model_id") !== "scribe_v2_realtime" || target.searchParams.get("language_code") !== "ar" ||
        target.searchParams.get("secondary_languages") !== "en" || target.searchParams.get("no_verbatim") !== "false" ||
        target.searchParams.has("transcript_edit")) throw Error("Unexpected Scribe settings");
    super("ws://" + location.host + "/scribe");
  }
};
const stages = {};
const originalInfo = console.info;
console.info = (...args) => {
  if (args[0] === "[YA-DOK voice]") stages[args[1].stage] = args[1].at_ms;
  originalInfo(...args);
};

async function run() {
  let captures = 0, recording = false, sends = 0, played = 0, clip;
  let done, failed;
  const downloaded = new Promise((ok, bad) => { done = ok; failed = bad; });
  const controller = new VoiceConversation({
    sessionId:"fixture", canContinue:() => true,
    capture(event, error, frame) {
      captures++; recording = true;
      const stop = startVoiceCapture(event, error, frame);
      return () => { stop(); recording = false; };
    },
    realtime:(signal, partial, fatal) => openRealtime(async () => "fixture", signal, partial, fatal),
    transcribe:async () => { throw Error("Unexpected fallback"); },
    send:async (content, id) => {
      if (recording || content !== "fixture final") throw Error("Unexpected canonical send");
      sends++;
      return {sessionId:"fixture", client_message_id:id, content, reply:"fixture reply"};
    },
    synthesize:async (_, signal) => ({stream:(await fetch("/tone", {signal})).body,
      onComplete(blob) { clip = blob; done(); }}),
    play:async (...args) => {
      if (recording) throw Error("Microphone overlap");
      played++;
      await playVoiceAudio(...args);
    },
    onState:state => { if (state.phase === "error") failed(Error(state.error)); },
  });
  try {
    controller.start({consent:true, mode:"train", autoSend:true});
    await downloaded;
    if (stages.playing === undefined || stages.playing >= stages.download_complete) throw Error("Playing did not precede EOF");
    if (controller.snapshot.phase !== "patient-speaking" || captures !== 1 || recording) throw Error("Unexpected capture before interrupt");
    controller.interrupt();
    if (controller.snapshot.phase !== "listening" || captures !== 2) throw Error("Interrupt failed");
    controller.stop();
    if (recording || sends !== 1 || played !== 1 || !clip.size) throw Error("Turn lifecycle failed");
    await playVoiceAudio(clip, new AbortController().signal, new VoiceTiming());
    return {stages, sends, played, captures, clipBytes:clip.size};
  } finally { controller.stop(); }
}
try {
  const result = await run();
  await fetch("/result", {method:"POST", body:JSON.stringify(result)});
} catch (error) {
  await fetch("/result", {method:"POST", body:JSON.stringify({error:error.message})});
}
