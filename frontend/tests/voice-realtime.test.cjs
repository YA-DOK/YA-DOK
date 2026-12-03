const {test} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {openRealtime, pcm16Frame, VoiceRequestError} = require(path.join(process.argv[2], "voice-realtime.js"));
const {VoiceConversation} = require(path.join(process.argv[2], "voice-conversation.js"));
const tick = () => new Promise(resolve => setImmediate(resolve));
const frame = new Float32Array(320).fill(.3);

function setup(t, options = {}) {
  const sockets = [], captures = [], sends = [], states = [];
  let fallbacks = 0;
  class Socket {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    sent = [];
    constructor(url) {
      const params = new URL(url).searchParams;
      assert.equal(params.get("model_id"), options.bilingual ? "scribe_v3_live" : "scribe_v2_realtime");
      assert.equal(params.get("multilang_mode"), options.bilingual ? "true" : null);
      assert.deepEqual(params.getAll("keyterms"),options.bilingual ? ["dry","بلغم","كحة","fever","حرارة"] : []);
      assert.equal(params.get("language_code"), options.bilingual ? null : "ar");
      assert.deepEqual(params.getAll("secondary_languages"), options.bilingual ? [] : ["en"]);
      assert.equal(params.has("transcript_edit"), false);
      assert.equal(params.get("no_verbatim"), "false");
      sockets.push(this);
    }
    event(type, text) { this.onmessage?.({data:JSON.stringify({message_type:type,text})}); }
    send(chunk) { this.sent.push(JSON.parse(chunk)); }
    close() { this.closed = true; }
  }
  const native = global.WebSocket;
  global.WebSocket = Socket;
  t.after(() => { global.WebSocket = native; });
  const controller = new VoiceConversation({
    diagnosticForTurn: options.diagnose ? () => options.diagnose : undefined,
    sessionId:"fixture", canContinue:() => true,
    capture(event, error, push) {
      const capture = {event, push, stopped:false};
      captures.push(capture); event({kind:"waiting"}); return () => { capture.stopped = true; };
    },
    realtime:(signal, partial, fatal, id, diagnose) => openRealtime(options.issue ?? (async () => "fixture"), signal, partial, fatal, options.bilingual, diagnose),
    transcribe:async () => { fallbacks++; if (options.batchError) throw options.batchError; return options.batchText ?? "batch"; },
    send:async q => { sends.push(q); return {sessionId:"fixture", client_message_id:"id", content:q, reply:"reply"}; },
    synthesize:async () => new Blob(["fixture"]),
    play:async () => new Promise(() => {}),
    onState:state => states.push(state),
  });
  controller.start({mode:options.mode ?? "train", autoSend:options.autoSend ?? true, consent:true});
  const stopSpeaking = (reason="silence") => captures[0].event({kind:"audio", wav:new ArrayBuffer(64), durationMs:800, reason});
  const feed = () => { captures[0].event({kind:"speech"}); for(let i=0;i<11;i++) captures[0].push(frame); };
  t.after(() => controller.stop());
  return {sockets, captures, sends, states, controller, stopSpeaking, feed, fallbackCount:() => fallbacks};
}

test("PCM is signed little endian at 16kHz for native and resampled 20ms frames", () => {
  for (const rate of [8000, 16000, 44100, 48000]) {
    const f = new Float32Array(rate / 50).fill(-1); f.fill(1, f.length / 2);
    const bytes = pcm16Frame(f); const data = new DataView(bytes.buffer);
    assert.equal(bytes.length, 640); assert.equal(data.getInt16(0, true), -32768);
    assert.equal(data.getInt16(622, true), 32767);
  }
  const oscillation = Float32Array.from({length:960}, (_, i) => [1, 0, -1][i%3]);
  assert.ok(pcm16Frame(oscillation).every(b => b === 0));
});

for (const mode of ["train","test"]) test(mode + ": only the explicit commit can reach chat", async t => {
  const h = setup(t, {mode}); await tick(); const ws = h.sockets[0];
  ws.event("session_started"); h.feed(); ws.event("partial_transcript","partial");
  assert.equal(h.controller.snapshot.transcript, "partial");
  assert.deepEqual(h.sends, []); assert.ok(!h.captures[0].stopped);
  assert.equal(ws.sent.length, 2); assert.ok(ws.sent.every(x => !x.commit && x.sample_rate === 16000 && Buffer.from(x.audio_base_64,"base64").length === 3200));
  h.stopSpeaking(); h.stopSpeaking();
  assert.equal(ws.sent.filter(x => x.commit).length, 1);
  assert.equal(Buffer.from(ws.sent.at(-1).audio_base_64,"base64").length, 640);
  const late = ws.onmessage;
  ws.event("committed_transcript","final"); late({data:'{"message_type":"committed_transcript","text":"duplicate"}'});
  await tick(); assert.ok(ws.closed); assert.equal(h.fallbackCount(), 0);
  assert.deepEqual(h.sends, ["final"]);
});

for (const [partial,final,expected] of [
  ["الكحة","الكحة",1], ["بنتك عندها","بنتك عندها كام شهر؟",1],
  ["","ممكن تحكيلي هي تعبانة من إمتى؟",1],
  ["إيه","إيه  اللي حصل بعدها؟",1],
  ["الكحة dry","الكحة ببلغم؟",1], ["مش بتشرب","بتشرب عادي؟",1],
  ["الكحة","الكحة [غير واضح]",0],
  ["الحرارة وصلت كام","الحرارة وصلت كام؟",1],
]) test("review before submission: " + partial, async t => {
  const h=setup(t); await tick();
  const ws=h.sockets[0]; ws.event("session_started");h.feed();
  ws.event("partial_transcript",partial);h.stopSpeaking();ws.event("committed_transcript",final);await tick();
  assert.deepEqual(h.sends,expected ? [final] : []);
  if (!expected) assert.equal(h.controller.snapshot.phase,"review");
});

test("bilingual auto-send preserves the recognized alternatives", async t => {
  const h=setup(t,{bilingual:true}); await tick();
  const ws=h.sockets[0];ws.event("session_started");h.feed();
  const text="الكحة dry ولا ببلغم؟";
  ws.event("partial_transcript",text);h.stopSpeaking();ws.event("committed_transcript",text);await tick();
  assert.deepEqual(h.sends,[text]);
});

for (const mode of ["train","test"]) test(mode + " sends a completed batch result once", async t => {
  const batchText = "الحرارة وصلت كام";
  const h = setup(t, {mode, batchText, issue:async () => { throw Error("offline fixture"); }});
  await tick();
  h.feed(); h.stopSpeaking(); h.stopSpeaking();
  await tick();
  assert.equal(h.fallbackCount(), 1);
  assert.deepEqual(h.sends, [batchText]);
});

for (const tail of [1,2,3,4,5]) test("manual commit flushes " + tail + " residual frames in order", async t => {
  const h = setup(t);
  await tick();
  const ws = h.sockets[0];
  ws.event("session_started");
  h.captures[0].event({kind:"speech"});
  for (let i=1; i<=10+tail; i++) h.captures[0].push(new Float32Array(320).fill(i/32));
  h.stopSpeaking();
  h.stopSpeaking();
  assert.deepEqual(ws.sent.map(chunk=>chunk.commit), [false,false,true]);
  const chunks = ws.sent.map(chunk=>Buffer.from(chunk.audio_base_64,"base64"));
  assert.equal(chunks[2].length,tail*640);
  const pcm = Buffer.concat(chunks);
  for (let i=0;i<10+tail;i++) assert.equal(pcm.readInt16LE(i*640),Math.round((i+1)*32767/32));
  ws.event("committed_transcript","إيه اللي حصل؟");
  await tick();
  assert.deepEqual(h.sends,["إيه اللي حصل؟"]);
});

test("authorized diagnostic follows original words through one send and ignores edited events", async t => {
  const trace = {};
  const h = setup(t, {mode:"test", autoSend:false, diagnose:(field,value) => { trace[field] = value; }});
  await tick();
  const ws = h.sockets[0];
  ws.onmessage({data:JSON.stringify({message_type:"session_started",config:{model_id:"scribe_v2_realtime",sample_rate:16000,language_code:"ar",private_field:"do-not-copy"}})});
  h.feed();
  ws.event("partial_transcript","يا");
  ws.onmessage({data:JSON.stringify({message_type:"edited_transcript",edited_text:"rewritten"})});
  h.stopSpeaking();
  const final = "آه،  يا عمها كم سنة؟";
  ws.event("committed_transcript",final);
  await tick();
  assert.equal(h.controller.snapshot.transcript, final);
  assert.deepEqual(h.sends, []);
  void h.controller.confirm();
  void h.controller.confirm();
  await tick();
  assert.deepEqual(h.sends, [final]);
  assert.equal(trace["last provider partial"], "يا");
  assert.equal(trace["provider committed text"], final);
  assert.equal(trace["submitted question"], final);
  assert.match(trace["provider handshake"], /scribe_v2_realtime/);
  assert.match(trace["audio sent"], /3520 samples.*final chunk 320 samples/);
  assert.doesNotMatch(JSON.stringify(trace), /token=|do-not-copy|rewritten/);
});

test("a provider-reported editing instruction stops before uploading speech", async t => {
  const h = setup(t);
  await tick();
  const ws = h.sockets[0];
  ws.onmessage({data:JSON.stringify({message_type:"session_started",config:{transcript_edit:"rewrite"}})});
  h.feed();
  h.stopSpeaking();
  assert.equal(h.controller.snapshot.phase,"error");
  assert.deepEqual(ws.sent,[]);
  assert.deepEqual(h.sends,[]);
  assert.equal(h.fallbackCount(),0);
});

test("connection lost before commit uses original recording exactly once", async t => {
  const h = setup(t); await tick(); const ws = h.sockets[0];
  ws.event("session_started"); h.feed(); ws.onerror(); h.stopSpeaking(); h.stopSpeaking();
  await tick(); assert.equal(h.fallbackCount(), 0); assert.equal(h.controller.snapshot.phase, "fallback");
  h.controller.useRecording(); h.controller.useRecording(); await tick();
  assert.equal(h.fallbackCount(), 1); assert.deepEqual(h.sends, ["batch"]);
});

test("recovering a capped recording preserves the need to edit or discard", async t => {
  const h = setup(t); await tick();
  const ws = h.sockets[0]; ws.event("session_started");
  h.feed(); ws.onerror(); h.stopSpeaking("limit"); await tick();
  h.controller.useRecording(); await tick();
  assert.equal(h.controller.snapshot.phase, "review");
  assert.equal(h.fallbackCount(), 1);
  assert.deepEqual(h.sends, []);
});

test("late handshake uses batch and never opens a stale socket", async t => {
  let ready;
  const h = setup(t, {issue:() => new Promise(ok => { ready = ok; })});
  h.feed(); h.stopSpeaking(); ready("fixture"); await tick();
  assert.equal(h.sockets.length, 0); assert.deepEqual(h.sends, ["batch"]);
});

for (const outcome of ["empty","insufficient_audio_activity","lost_after_commit","cancel"]) {
  test(outcome + ": no fallback, duplicate charge or phantom question", async t => {
    const h = setup(t); await tick(); const ws = h.sockets[0];
    ws.event("session_started"); h.feed(); h.stopSpeaking();
    if (outcome === "cancel") { h.controller.stop(); ws.event("committed_transcript","late"); }
    else if (outcome === "lost_after_commit") ws.onclose();
    else if (outcome === "empty") ws.event("committed_transcript","  ");
    else ws.event(outcome);
    await tick(); assert.deepEqual(h.sends, []); assert.equal(h.fallbackCount(), 0); assert.ok(ws.closed);
    assert.equal(h.captures.length, 1); assert.ok(h.captures[0].stopped);
  });
}
test("session authorization or issuance limit failure stops capture", async t => {
  const h = setup(t, {issue:async () => { throw new VoiceRequestError(429, "limit"); }});
  await tick(); assert.equal(h.controller.snapshot.phase, "error"); assert.ok(h.captures[0].stopped);
  h.stopSpeaking(); await tick(); assert.equal(h.fallbackCount(), 0); assert.deepEqual(h.sends, []);
});
test("batch no-speech 422 waits for a fresh user action", async t => {
  const h = setup(t, {issue:async () => {throw Error("connection");},batchError:new VoiceRequestError(422,"No speech")});
  await tick(); h.feed(); h.stopSpeaking(); await tick();
  assert.equal(h.controller.snapshot.phase, "error"); assert.deepEqual(h.sends, []);
  assert.equal(h.captures.length, 1); assert.equal(h.fallbackCount(), 1);
});
