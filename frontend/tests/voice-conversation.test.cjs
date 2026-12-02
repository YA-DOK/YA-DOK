const {test}=require('node:test');
const assert=require('node:assert/strict');
const {VoiceConversation}=require(process.argv[2]);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject};};
function setup(overrides={}) {
  const captures=[],calls=[],states=[];
  let allowed=true;
  const playback=deferred();
  const committed=content=>({sessionId:'session-a',client_message_id:'msg-1',content,reply:'patient reply'});
  const c=new VoiceConversation({sessionId:'session-a',canContinue:()=>allowed,
    capture:(event,error)=>{const entry={event,error,stopped:false};captures.push(entry);event({kind:'waiting'});return ()=>{entry.stopped=true;};},
    realtime:signal=>({push(){},close(){},finish:async()=>{
      if (overrides.transcribe) return overrides.transcribe(undefined,signal);
      calls.push(['stt',signal]);return 'question';
    }}),
    transcribe:async()=>{throw Error('Unexpected batch request');},
    send:async content=>{calls.push(['send',content]);return committed(content);},
    synthesize:async(reply,signal)=>{calls.push(['tts',reply,signal]);return new Blob(['audio']);},
    play:async(blob,signal)=>{calls.push(['play',blob,signal]);await playback.promise;},
    onState:state=>states.push(state),...overrides});
  const start=(mode='train',autoSend=true,consent=true)=>c.start({mode,autoSend,consent});
  const audio=(reason='silence',index=captures.length-1)=>captures[index].event({kind:'audio',wav:new ArrayBuffer(44),durationMs:500,reason});
  return {c,start,audio,captures,calls,states,playback,committed,deny:()=>{allowed=false;}};
}
test('consent and session required',()=>{const h=setup();assert.equal(h.start('train',true,false),false);h.deny();assert.equal(h.start(),false);assert.equal(h.captures.length,0);});
test('one microphone capture at a time',()=>{const h=setup();assert.equal(h.start(),true);assert.equal(h.start(),false);h.captures[0].event({kind:'speech'});assert.equal(h.c.snapshot.phase,'student-speaking');h.c.stop();assert.ok(h.captures[0].stopped);});
test('train automatic turn, committed identity, no microphone during playback, resumes',async()=>{const h=setup();h.start();h.audio();await tick();assert.equal(h.c.snapshot.phase,'patient-speaking');assert.ok(h.captures[0].stopped);assert.equal(h.captures.length,1);assert.deepEqual(h.calls.map(x=>x[0]),['stt','send','tts','play']);assert.deepEqual(h.calls[2][1],h.committed('question'));h.playback.resolve();await tick();assert.equal(h.c.snapshot.phase,'listening');assert.equal(h.captures.length,2);h.c.stop();});
test('test manual mode sends an edited transcript once',async()=>{const h=setup();h.start('test',false);h.audio();await tick();assert.equal(h.c.snapshot.phase,'review');assert.deepEqual(h.calls.map(x=>x[0]),['stt']);h.c.edit(' corrected ');const p=h.c.confirm();await tick();await h.c.confirm();assert.deepEqual(h.calls.filter(x=>x[0]==='send'),[['send','corrected']]);h.c.stop();h.playback.resolve();await p;});
test('train manual mode waits for confirmation',async()=>{const h=setup();h.start('train',false);h.audio();await tick();assert.equal(h.c.snapshot.phase,'review');assert.equal(h.calls.length,1);h.c.stop();});
test('recording limit forces review in auto mode',async()=>{const h=setup();h.start();h.audio('limit');await tick();assert.equal(h.c.snapshot.phase,'review');assert.equal(h.calls.length,1);h.c.stop();});
test('discard does not send and reopens listening',async()=>{const h=setup();h.start('test',false);h.audio();await tick();h.c.discard();assert.equal(h.c.snapshot.phase,'listening');assert.equal(h.captures.length,2);assert.equal(h.calls.length,1);h.c.stop();});
test('timeout stops instead of retry loop',()=>{const h=setup();h.start();h.captures[0].event({kind:'timeout'});assert.equal(h.c.snapshot.phase,'error');assert.equal(h.captures.length,1);assert.ok(h.captures[0].stopped);});
test('stop during STT ignores late transcript',async()=>{const d=deferred();let sig;const h=setup({transcribe:(_wav,signal)=>{sig=signal;return d.promise;}});h.start();h.audio();h.c.stop();assert.ok(sig.aborted);d.resolve('late');await tick();assert.equal(h.c.snapshot.phase,'idle');assert.equal(h.calls.length,0);});
test('duplicate stale microphone callback ignored',async()=>{const h=setup();h.start();h.audio();h.audio();await tick();assert.equal(h.calls.filter(x=>x[0]==='stt').length,1);h.c.stop();h.playback.resolve();});
test('stop during canonical POST prevents late audio',async()=>{const d=deferred();const h=setup({send:()=>d.promise});h.start();h.audio();await tick();assert.equal(h.c.snapshot.phase,'thinking');h.c.stop();d.resolve(h.committed('question'));await tick();assert.equal(h.c.snapshot.phase,'idle');assert.equal(h.calls.filter(x=>x[0]==='tts').length,0);});
test('stale response from previous run does not affect new capture',async()=>{const d=deferred();const h=setup({transcribe:()=>d.promise});h.start();h.audio();h.c.stop();h.start();d.resolve('late');await tick();assert.equal(h.c.snapshot.phase,'listening');assert.equal(h.calls.length,0);h.c.stop();});
test('wrong-session reply is never synthesized',async()=>{const h=setup({send:async content=>({sessionId:'other',client_message_id:'msg',content,reply:'x'})});h.start();h.audio();await tick();assert.equal(h.c.snapshot.phase,'error');assert.equal(h.calls.filter(x=>x[0]==='tts').length,0);});
test('failed chat preserves transcript without automatic retry',async()=>{const h=setup({send:async()=>null});h.start();h.audio();await tick();assert.equal(h.c.snapshot.phase,'error');assert.equal(h.c.snapshot.transcript,'question');assert.equal(h.captures.length,1);});
test('TTS failure never repeats saved question',async()=>{const h=setup({synthesize:async()=>{throw Error('TTS unavailable');}});h.start();h.audio();await tick();assert.equal(h.c.snapshot.phase,'error');assert.equal(h.c.snapshot.transcript,'');assert.equal(h.calls.filter(x=>x[0]==='send').length,1);});
test('playback interrupt aborts old audio and resumes listening',async()=>{const h=setup();h.start();h.audio();await tick();const sig=h.calls.find(x=>x[0]==='play')[2];h.c.interrupt();assert.ok(sig.aborted);assert.equal(h.c.snapshot.phase,'listening');assert.equal(h.captures.length,2);h.playback.resolve();await tick();assert.equal(h.captures.length,2);h.c.stop();});
test('paused session blocks next stage after STT',async()=>{const d=deferred();const h=setup({transcribe:()=>d.promise});h.start();h.audio();h.deny();d.resolve('question');await tick();assert.equal(h.c.snapshot.phase,'idle');assert.equal(h.calls.length,0);});
test('microphone error stops the run',()=>{const h=setup();h.start();h.captures[0].error(new Error('permission denied'));assert.equal(h.c.snapshot.phase,'error');assert.ok(h.captures[0].stopped);});
