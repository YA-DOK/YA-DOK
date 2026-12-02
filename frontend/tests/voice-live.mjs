// Opt-in fixture served only by scripts/point06_live_acceptance.py on loopback.
import {VoiceConversation} from "./voice-conversation";
import {startVoiceCapture} from "./voice-capture";
import {openRealtime, VoiceRequestError} from "./voice-realtime";
import {playVoiceAudio} from "./voice-playback";
import {VoiceTiming} from "./voice-timing";

const [bearer, sessionId, scenario, languageTrial, scribeTrial, saveClip] = location.hash.slice(1).split("/");
const recognitionOnly = ["multilingual", "keyterms"].includes(scribeTrial);
history.replaceState(null, "", location.pathname);
const base = "/simulation/sessions/" + sessionId;
const stats = {stages:{}, partials:0, chunks:0, commits:0, sends:0, syntheses:0, batches:0, captures:0};
const stages = stats.stages;
const mark = (name) => { stages[name] ??= Math.round(performance.now()); };
console.info = (label, event) => {
  if (label === "[YA-DOK voice]") stages[event.stage] ??= event.at_ms;
};
const NativeSocket = window.WebSocket;
window.WebSocket = class extends NativeSocket {
  constructor(url) {
    if (new URL(url).origin !== "wss://api.elevenlabs.io") throw Error("provider origin");
    const target = new URL(url);
    if (scribeTrial === "multilingual") {
      target.searchParams.set("model_id", "scribe_v3_live");
      target.searchParams.set("multilang_mode", "true");
      target.searchParams.delete("language_code");
      target.searchParams.delete("secondary_languages");
    }
    if (scenario === "mixed" && languageTrial === "1") {
      target.searchParams.set("language_code", "ar");
      target.searchParams.set("secondary_languages", "en");
    }
    super(target);
    this.addEventListener("message", ({data}) => {
      const msg = JSON.parse(data);
      if (msg.message_type === "session_started") mark("session_started");
      if (msg.message_type === "partial_transcript" && msg.text?.trim()) {
        stats.partials++;
        mark("provider_partial");
      }
      if (msg.message_type === "committed_transcript") mark("provider_final");
      if (/^(auth_error|input_error|quota_exceeded|transcriber_error|commit_throttled|rate_limited|error|unaccepted_terms|insufficient_audio_activity)$/.test(msg.message_type)) stats.socketError = msg.message_type;
    });
  }
  send(data) {
    if (JSON.parse(data).commit) { stats.commits++; mark("commit_sent"); }
    else stats.chunks++;
    super.send(data);
  }
};

// Observe this element's decoded output only. No microphone or system-output monitoring.
const ctx = new AudioContext();
await ctx.resume();
const NativeAudio = window.Audio;
let activeElement, recording = false, overlap = false, replaying = false;
window.Audio = class extends NativeAudio {
  constructor() {
    super();
    activeElement = this;
    const source = ctx.createMediaElementSource(this);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser).connect(ctx.destination);
    const samples = new Float32Array(analyser.fftSize);
    const key = replaying ? "replay_signal" : "output_signal";
    const timer = setInterval(() => {
      analyser.getFloatTimeDomainData(samples);
      if (samples.some(x => Math.abs(x) > 0.002)) { mark(key); clearInterval(timer); }
    }, 8);
    this.addEventListener("emptied", () => {
      if (!this.hasAttribute("src")) { clearInterval(timer); source.disconnect(); analyser.disconnect(); }
    });
    this.addEventListener("playing", () => {
      if (recording) overlap = true;
      stats.rate = this.playbackRate; stats.preservesPitch = this.preservesPitch;
    });
  }
};

async function post(path, body, id, signal, mime="application/json") {
  const response = await fetch(base + path, {method:"POST", signal, headers:{
    Authorization:"Bearer "+bearer, "X-YADOK-Voice-Consent":"1",
    "X-YADOK-Turn-ID":id, "Content-Type":mime,
  }, body});
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    stats.httpStatus = response.status;
    if (/^[A-Z_]{2,50}$/.test(failure.detail?.code)) stats.routeError = failure.detail.code;
    throw new VoiceRequestError(response.status, "route");
  }
  return response;
}
const clean = s => s.normalize("NFKC").replace(/[\u064b-\u065f\u0670\u0640]/g,"").replace(/[أإآ]/g,"ا").replace(/[هة]/g,"ه").replace(/[^\p{L}\p{N}]+/gu," ").trim().toLowerCase();
function score(content) {
  const t = clean(content);
  const references = {history:"ممكن تحكيلي بنتك مالها",temperature:"الحرارة وصلت كام وبقالها قد إيه",mixed:"الكحة dry ولا ببلغم",mixed_phrase:"بالنسبة للكحة عندها is it a dry cough ولا فيها بلغم",fallback:"الحرارة وصلت كام وبقالها قد إيه"};
  const slots = scenario === "history" ? [/تحكي|تحك/, /بنت/, /مالها/] :
    scenario.startsWith("mixed") ? [/كح/, /\bdry\b|دراي/, /بلغم/] : [/حرار/, /وصل/, /كام|كم/, /بقال|بقل|قد اي/];
  references.peak = "الحرارة وصلت كام";
  references.age = "بنتك عندها كام شهر";
  references.peak_batch = "أعلى حرارة قستيها كانت كام";
  if (scenario === "peak_batch") slots.splice(0, slots.length, /اعل/, /حرار/, /قس/, /كام|كم/);
  references.wet_only = "الكحة فيها بلغم";
  if (scenario === "wet_only") {
    stats.insertedDry = /dry|دراي/.test(t);
    slots.splice(0, slots.length, /كح/, /بلغم/);
  }
  if (scenario === "peak") slots.splice(3);
  if (scenario === "age") slots.splice(0, slots.length, /بنت/, /عند/, /شهر/);
  stats.exact = clean(references[scenario]) === t;
  stats.slots = slots.map(test => test.test(t));
  if (scenario.startsWith("mixed")) stats.latinDry = /\bdry\b/.test(t);
}

let clip, lastPayload, lastReply, interrupted = false, terminal = false, complete;
const outcome = new Promise(resolve => { complete = resolve; });
const ctrl = new VoiceConversation({
  sessionId, canContinue:() => !terminal,
  capture(event, error, frame) {
    stats.captures++;
    if (interrupted) {
      stats.interruptCapture = activeElement.paused;
      // Reacquire the fake device, then stop before arming another paid token.
      return startVoiceCapture(ev => {
        if (ev.kind === "waiting") {
          stats.micReacquired = true;
          terminal = true; ctrl.stop(); complete();
        }
      }, () => { terminal = true; ctrl.stop(); complete(); });
    }
    recording = true;
    const stop = startVoiceCapture(event, error, frame);
    return () => { stop(); recording = false; };
  },
  realtime:(signal, partial, fatal, id) => openRealtime(async s => {
    if (scenario === "fallback" || scenario === "peak_batch") throw Error("injected pre-audio connection failure");
    return (await (await post("/voice/realtime-token", null, id, s)).json()).token;
  }, signal, partial, fatal, scribeTrial === "keyterms"),
  async transcribe(wav, signal, id) {
    if (recognitionOnly) throw Error("No batch during recognition comparison");
    stats.batches++;
    return (await (await post("/voice/transcribe", wav, id, signal, "audio/wav")).json()).text;
  },
  async send(content, id) {
    stats.sends++; score(content);
    lastPayload = JSON.stringify({content,client_message_id:id});
    lastReply = await (await post("/messages",lastPayload,id)).json();
    stats.intent = lastReply.intent; stats.answerability = lastReply.answerability;
    stats.factCount = lastReply.fact_ids.length;
    if (scenario === "temperature" || scenario === "fallback") {
      const answer = clean(lastReply.reply);
      stats.peak39 = /39|٣٩|تسع[هة]? و?تلاتين|تسع[هة]? و?ثلاثين/.test(answer);
      stats.threeDays = /(?:3|٣|تلات[هة]?|ثلاث[هة]?)\s*(?:ايام|يام)/.test(answer);
    }
    stats.luna = lastReply.model === "openai/gpt-6-luna";
    stats.groundedRule = lastReply.model === "rules:grounded-history";
    return {sessionId:lastReply.session_id, content, client_message_id:lastReply.client_message_id, reply:lastReply.reply};
  },
  async synthesize(_, signal, id) {
    stats.syntheses++;
    const res = await post("/voice/speak?stream_audio=true",lastPayload,id,signal);
    return {stream:res.body,onComplete:blob => {clip=blob;}};
  },
  async play(audio, signal, timing) {
    if (recording) overlap = true;
    await playVoiceAudio(audio,signal,timing);
    terminal = true; complete();
  },
  onState(state) {
    stats.phase = state.phase;
    if (recognitionOnly && state.phase === "review") {
      score(state.transcript); terminal = true; complete();
    }
    if (!recognitionOnly && state.phase === "review") queueMicrotask(() => {
      if (ctrl.snapshot.phase !== "review") return;
      score(state.transcript);
      if (!stats.exact) { stats.fixtureReferenceMismatch=true; terminal=true; complete(); return; }
      stats.fixtureConfirmed = true;
      void ctrl.confirm();
    });
    if (state.phase === "error" || state.phase === "fallback") {terminal=true; complete();}
  },
});
const monitor = setInterval(() => {
  if (!clip || !stages.output_signal || interrupted || ctrl.snapshot.phase !== "patient-speaking") return;
  interrupted = true;
  stats.interruptWhilePlaying = !activeElement.paused;
  ctrl.interrupt();
  stats.interruptStopped = activeElement.paused;
}, 12);
const deadline = setTimeout(() => {stats.timeout=true;terminal=true;ctrl.stop();complete();},75000);
try {
  // This paid synthetic fixture only authorizes its scripted reference. The
  // application's ordinary Train auto-send is exercised by the offline suite.
  ctrl.start({consent:true, mode:"train", autoSend:false});
  await outcome;
  if (clip && lastReply) {
    if (saveClip === "1") stats.sampleSaved = (await fetch("/sample",{method:"POST",headers:{Authorization:"Bearer "+bearer},body:clip})).ok;
    stats.bytes = clip.size;
    const repeated = await (await post("/messages",lastPayload,lastReply.client_message_id)).json();
    stats.idempotent = repeated.request_id === lastReply.request_id && repeated.reply === lastReply.reply;
    replaying = true;
    await playVoiceAudio(clip,new AbortController().signal,new VoiceTiming());
  }
} catch { stats.fixtureError=true; }
finally {
  clearInterval(monitor); clearTimeout(deadline); terminal = true; ctrl.stop();
  stats.overlap = overlap;
  await ctx.close();
  await fetch("/result",{method:"POST",headers:{Authorization:"Bearer "+bearer,"Content-Type":"application/json"},body:JSON.stringify(stats)});
}
