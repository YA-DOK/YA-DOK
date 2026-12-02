/** Local, single-turn energy VAD. No network or storage. */
export const FRAME_MS = 20;
export const START_LEVEL = 0.018;
export const END_LEVEL = 0.012;
export type VadResult = { kind: "audio"; wav: ArrayBuffer; durationMs: number; trailingSilenceMs: number; reason: "silence" | "limit" } | { kind: "timeout" };
export type VadEvent = { kind: "speech" | "waiting" } | VadResult;

export function encodeWav(frames: Float32Array[], rate: number): ArrayBuffer {
  const count = frames.reduce((n, f) => n + f.length, 0);
  const buffer = new ArrayBuffer(44 + count * 2);
  const v = new DataView(buffer);
  const tag = (at: number, s: string) => { for (let i = 0; i < s.length; i++) v.setUint8(at+i, s.charCodeAt(i)); };
  tag(0, "RIFF"); v.setUint32(4, buffer.byteLength-8, true); tag(8,"WAVE");
  tag(12,"fmt "); v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
  v.setUint32(24,rate,true); v.setUint32(28,rate*2,true); v.setUint16(32,2,true); v.setUint16(34,16,true);
  tag(36,"data"); v.setUint32(40,count*2,true);
  let offset=44;
  for (const frame of frames) for (const x of frame) {
    const s=Number.isFinite(x) ? Math.max(-1,Math.min(1,x)) : 0;
    v.setInt16(offset, Math.round(s < 0 ? s*32768 : s*32767),true); offset+=2;
  }
  return buffer;
}

export class TurnVad {
  readonly frameSize: number;
  private pre: Float32Array[] = [];
  private frames: Float32Array[] = [];
  private state: "waiting" | "speech" | "done" = "waiting";
  private startRun=0;
  private voiced=0;
  private quiet=0;
  private elapsed=0;
  private streaming = false;
  constructor(readonly rate: number, private readonly onFrame?: (frame: Float32Array) => void) {
    if (!Number.isInteger(rate) || rate < 8000 || rate > 48000 || rate % 50 !== 0) throw new Error("Unsupported microphone sample rate");
    this.frameSize=rate/50;
  }
  cancel() { this.state="done"; this.frames=[]; this.pre=[]; }
  push(input: Float32Array): VadEvent | undefined {
    if (this.state === "done") return;
    if (input.length !== this.frameSize) throw new Error("Invalid audio frame size");
    const frame=input.slice();
    let sum=0; for (const x of frame) sum+=Number.isFinite(x) ? x*x : 0;
    const rms=Math.sqrt(sum/frame.length);
    this.elapsed++;
    if (this.state === "waiting") {
      this.pre.push(frame); if (this.pre.length>15) this.pre.shift();
      this.startRun=rms>=START_LEVEL ? this.startRun+1 : 0;
      if (this.startRun>=3) {
        this.frames=this.pre; this.pre=[]; this.state="speech"; this.voiced=3; this.quiet=0;
        return {kind:"speech"};
      }
      if (this.elapsed>=1000) { this.cancel(); return {kind:"timeout"}; }
      return;
    }
    this.frames.push(frame);
    if (rms>=END_LEVEL) { this.voiced++; this.quiet=0; } else this.quiet++;
    // Release pre-roll once speech is confirmed. Drop isolated noise bursts.
    if (this.streaming) this.onFrame?.(frame);
    else if (this.voiced >= 9) {
      this.streaming = true;
      for (const buffered of this.frames) this.onFrame?.(buffered);
    }
    const limit=this.frames.length>=600;
    if (this.quiet<40 && !limit) return;
    if (this.voiced<9) {
      this.frames=[]; this.pre=[]; this.startRun=0; this.voiced=0; this.quiet=0; this.state="waiting";
      if (this.elapsed>=1000) { this.cancel(); return {kind:"timeout"}; }
      return {kind:"waiting"};
    }
    // Quiet frames can contain final consonants. Give fallback STT the same tail as realtime.
    const frames=this.frames;
    const wav=encodeWav(frames,this.rate);
    this.cancel();
    return {kind:"audio",wav,durationMs:frames.length*FRAME_MS,trailingSilenceMs:this.quiet*FRAME_MS,reason:limit?"limit":"silence"};
  }
}
