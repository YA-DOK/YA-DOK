const test = require('node:test');
const assert = require('node:assert/strict');
const {playVoiceAudio}=require(process.argv[2]);
let reads, played, ended, audio, revoked, mode;
const orig = {Audio:global.Audio, MediaSource:global.MediaSource, create:URL.createObjectURL, revoke:URL.revokeObjectURL};
class SB extends EventTarget {
  constructor(){super(); this.n=0; this.buffered={length:1,start:()=>0,end:()=>0.3};}
  appendBuffer(){this.n++; if(mode==='append-error')throw Error('bad'); queueMicrotask(()=>this.dispatchEvent(new Event('updateend'))); if(this.n===2 && audio?.pending){audio.onplaying?.();audio.pending();}}
}
class MS extends EventTarget {
  static isTypeSupported(){return mode!=='unsupported';}
  constructor(){super();this.readyState='closed';}
  addSourceBuffer(){return new SB();}
  endOfStream(){this.readyState='ended'; ended=true; queueMicrotask(()=>audio.onended?.());}
}
class A {
  constructor(){audio=this; this.currentTime=0;}
  set src(v){this.v=v; if(v instanceof MS)queueMicrotask(()=>{v.readyState='open';v.dispatchEvent(new Event('sourceopen'));});}
  play(){played++; assert.equal(this.playbackRate,.9); assert.equal(this.defaultPlaybackRate,.9); assert.equal(this.preservesPitch,true); if(this.v instanceof MS){return new Promise(r=>{this.pending=r;});} queueMicrotask(()=>this.onended?.());return Promise.resolve();}
  pause(){} removeAttribute(){} load(){}
}
function setup(m){mode=m; reads=0; played=0; ended=false; revoked=0;global.Audio=A;global.MediaSource=MS;URL.createObjectURL=x=>x;URL.revokeObjectURL=()=>revoked++;}
function stream(){return new ReadableStream({pull(c){reads++; if(reads<=2)c.enqueue(new Uint8Array([reads]));else c.close();}},{highWaterMark:0});}
test('reads second chunk while play promise is pending; caches exact bytes once',async()=>{setup('normal'); let cached; await playVoiceAudio({stream:stream(),onComplete:b=>cached=b},new AbortController().signal);assert.equal(reads,3);assert.equal(played,1);assert.equal(ended,true);assert.deepEqual([...new Uint8Array(await cached.arrayBuffer())],[1,2]);assert.equal(revoked,1);});
test('unsupported MSE uses same response buffered',async()=>{setup('unsupported');let cached;await playVoiceAudio({stream:stream(),onComplete:b=>cached=b},new AbortController().signal);assert.equal(reads,3);assert.equal(played,1);assert.equal(cached.size,2);});
test('append failure before playback falls back without another request',async()=>{setup('append-error');let cached;await playVoiceAudio({stream:stream(),onComplete:b=>cached=b},new AbortController().signal);assert.equal(reads,3);assert.equal(played,1);assert.equal(cached.size,2);assert.equal(revoked,2);});
test('abort cancels a stalled reader and does not cache',async()=>{setup('unsupported');let cancelled=false,cached=false; const controller=new AbortController();const s=new ReadableStream({pull(){},cancel(){cancelled=true;}});const p=playVoiceAudio({stream:s,onComplete:()=>cached=true},controller.signal);controller.abort();await assert.rejects(p,{name:'AbortError'});assert.equal(cancelled,true);assert.equal(cached,false);});
test('oversize response rejected without playback or cache',async()=>{setup('unsupported');const s=new ReadableStream({start(c){c.enqueue(new Uint8Array(4*1024*1024+1));c.close();}});await assert.rejects(playVoiceAudio({stream:s,onComplete:()=>assert.fail()},new AbortController().signal),/too large/);assert.equal(played,0);});
test('interrupt after EOF keeps the complete clip and replay uses those bytes', async () => {
  setup('normal');
  const controller = new AbortController();
  let clip, completions = 0;
  await assert.rejects(playVoiceAudio({stream:stream(), onComplete:blob => {
    completions++; clip = blob; controller.abort();
  }}, controller.signal), {name:'AbortError'});
  assert.equal(completions,1);
  assert.deepEqual([...new Uint8Array(await clip.arrayBuffer())],[1,2]);
  const count = reads;
  await playVoiceAudio(clip, new AbortController().signal);
  assert.equal(reads,count);
});

test('an interrupted HTTP body never creates a clip', async () => {
  setup('unsupported');
  let count = 0;
  const broken = new ReadableStream({pull(c) {
    if (++count === 1) c.enqueue(new Uint8Array([1]));
    else c.error(new Error('incomplete response'));
  }}, {highWaterMark:0});
  await assert.rejects(playVoiceAudio({stream:broken,onComplete:()=>assert.fail('cache')},new AbortController().signal),/incomplete/);
  assert.equal(played,0);
});
test.after(()=>{global.Audio=orig.Audio;global.MediaSource=orig.MediaSource;URL.createObjectURL=orig.create;URL.revokeObjectURL=orig.revoke;});
