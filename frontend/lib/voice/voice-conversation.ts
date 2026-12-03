import { REVIEW_BATCH, type LiveTranscript } from "./voice-realtime";
import { VoiceTiming } from "./voice-timing";
import type { VadEvent } from "./voice-vad";
import type { VoiceAudio } from "./voice-playback";

export type VoicePhase = "idle" | "listening" | "student-speaking" | "transcribing" | "review" | "fallback" | "thinking" | "generating" | "patient-speaking" | "error";
export type VoiceState = { phase: VoicePhase; transcript: string; error: string };
export type CommittedReply = { sessionId: string; client_message_id: string; content: string; reply: string };
type Diagnostic = (field: string, value: string) => void;
export type VoiceDependencies = {
  diagnosticForTurn?: (turnId: string) => Diagnostic | undefined;
  sessionId: string;
  canContinue: () => boolean;
  capture: (onEvent: (event: VadEvent) => void, onError: (error: unknown) => void, onFrame: (frame: Float32Array) => void, diagnose?: Diagnostic) => () => void;
  realtime?: (signal: AbortSignal, partial: (text: string) => void, fatal: (cause: Error) => void, turnId: string, diagnose?: Diagnostic) => LiveTranscript | undefined;
  transcribe: (wav: ArrayBuffer, signal: AbortSignal, turnId: string, diagnose?: Diagnostic) => Promise<string>;
  send: (content: string, turnId: string) => Promise<CommittedReply | null>;
  synthesize: (reply: CommittedReply, signal: AbortSignal, turnId: string) => Promise<VoiceAudio>;
  play: (audio: VoiceAudio, signal: AbortSignal, timing: VoiceTiming) => Promise<void>;
  onState: (state: VoiceState) => void;
};

/** One half-duplex conversation. No direct chat POST, automatic retry, or persisted audio. */
export class VoiceConversation {
  private state: VoiceState = {phase:"idle", transcript:"", error:""};
  private run: AbortController | null = null;
  private captureStop: (() => void) | null = null;
  private captureToken = 0;
  private autoSend = false;
  private timing!: VoiceTiming;
  private diagnose?: Diagnostic;
  private live?: LiveTranscript;
  private savedRecording?: {wav:ArrayBuffer; clipped:boolean};
  constructor(private readonly deps: VoiceDependencies) {}
  get snapshot(): VoiceState { return {...this.state}; }
  private publish(phase: VoicePhase, transcript = this.state.transcript, error = "") {
    this.state = {phase, transcript, error};
    this.deps.onState(this.snapshot);
  }
  private stopCapture() {
    this.captureToken++;
    const stop = this.captureStop;
    this.captureStop = null;
    stop?.();
  }
  private current(run: AbortController) { return this.run === run && !run.signal.aborted; }
  private allowed(run: AbortController) {
    if (!this.current(run)) return false;
    if (!this.deps.canContinue()) { this.stop(); return false; }
    return true;
  }
  private endRun() {
    const run = this.run;
    this.run = null;
    this.stopCapture();
    run?.abort();
    this.savedRecording = undefined;
    this.live?.close();
    this.live = undefined;
  }
  stop() { this.endRun(); this.publish("idle"); }
  private fail(run: AbortController, cause: unknown) {
    if (!this.current(run)) return;
    this.endRun();
    this.publish("error", this.state.transcript, cause instanceof Error ? cause.message : "Voice conversation failed. Type your question instead.");
  }
  start(options: {consent: boolean; mode?: "train" | "test"; autoSend: boolean}): boolean {
    if (this.run || !options.consent || !this.deps.canContinue()) return false;
    this.autoSend = options.autoSend;
    this.run = new AbortController();
    this.listen(this.run);
    return true;
  }
  private listen(run: AbortController) {
    if (!this.allowed(run)) return;
    this.stopCapture();
    this.publish("listening", "");
    if (!this.allowed(run)) return;
    this.timing = new VoiceTiming();
    this.diagnose = this.deps.diagnosticForTurn?.(this.timing.id);
    const token = this.captureToken;
    const active = () => this.current(run) && token === this.captureToken;
    try {
      const stop = this.deps.capture(event => {
        if (!active() || !this.allowed(run)) return;
        if (event.kind === "waiting") {
          this.publish("listening", "");
          this.live ??= this.deps.realtime?.(run.signal, text => {
            if (active() && this.allowed(run) && this.state.phase === "student-speaking") {
              this.timing.mark("partial_transcript");
              this.publish("student-speaking", text);
            }
          }, cause => this.fail(run, cause), this.timing.id, this.diagnose);
        }
        else if (event.kind === "speech") this.publish("student-speaking");
        else if (event.kind === "timeout") this.fail(run, new Error("No speech detected. Start voice again when ready."));
        else if (event.kind === "audio") {
          this.timing.mark("end_of_speech", performance.now() - (event.trailingSilenceMs || 0));
          this.stopCapture();
          if (event.reason === "limit") this.timing.mark("review_capture_limit");
          void this.processAudio(run, event.wav, event.reason === "limit");
        }
      }, cause => { if (active()) this.fail(run, cause); }, frame => {
        if (active() && this.allowed(run)) this.live?.push(frame);
      }, this.diagnose);
      if (active()) this.captureStop = stop;
      else stop();
    } catch (cause) { this.fail(run, cause); }
  }
  private async processAudio(run: AbortController, wav: ArrayBuffer, requireReview: boolean) {
    if (!this.allowed(run)) return;
    this.publish("transcribing", "");
    try {
      const live = this.live;
      let text = live ? await live.finish() : null;
      if (!this.allowed(run)) return;
      this.live = undefined;
      if (text === REVIEW_BATCH) {
        this.savedRecording = {wav, clipped:requireReview};
        this.publish("fallback", "");
        return;
      }
      if (text === null) {
        this.timing.mark(live ? "batch_fallback" : "batch_stt");
        text = (await this.deps.transcribe(wav, run.signal, this.timing.id, this.diagnose)).trim();
        if (this.allowed(run)) this.diagnose?.("batch draft", text);
      }
      if (!this.allowed(run)) return;
      this.timing.mark("committed_transcript");
      if (!text || text.length > 1000) throw new Error("Invalid transcript. Please use a shorter question.");
      if (!/[\p{L}\p{N}]/u.test(text)) throw new Error("No speech recognized. Start voice again when ready.");
      // A provider-marked gap or a capture cut short can be corrected by the student.
      requireReview ||= /\[(?:inaudible|unintelligible|unclear|غير (?:واضح|مفهوم))\]/iu.test(text);
      this.publish("review", text);
      if (this.autoSend && !requireReview && this.state.phase === "review") await this.confirm();
    } catch (cause) { this.fail(run, cause); }
  }
  edit(text: string) {
    if (this.state.phase === "review") {
      const draft = text.slice(0, 1000);
      this.diagnose?.("student edit", draft);
      this.publish("review", draft);
    }
  }
  useRecording() {
    if (!this.run || this.state.phase !== "fallback" || !this.savedRecording) return;
    const recording = this.savedRecording;
    this.savedRecording = undefined;
    void this.processAudio(this.run, recording.wav, recording.clipped);
  }
  discard() {
    if (this.run && (this.state.phase === "review" || this.state.phase === "fallback")) {
      this.savedRecording = undefined;
      this.listen(this.run);
    }
  }
  async confirm(): Promise<void> {
    const run = this.run;
    if (!run || this.state.phase !== "review" || !this.allowed(run)) return;
    const content = this.state.transcript.trim();
    if (!content || content.length > 1000) return;
    this.publish("thinking", content);
    try {
      if (!this.allowed(run)) return;
      this.timing.mark("f04_start");
      this.diagnose?.("submitted question", content);
      const reply = await this.deps.send(content, this.timing.id);
      if (!this.allowed(run)) return;
      if (!reply || reply.sessionId !== this.deps.sessionId || reply.content !== content || !reply.client_message_id || !reply.reply.trim()) throw new Error("Question not confirmed. Check chat and retry manually.");
      // The canonical chat is saved. A TTS failure must not resend the question.
      this.timing.mark("f04_validated_committed");
      this.diagnose?.("saved message ID", reply.client_message_id);
      this.publish("generating", "");
      if (!this.allowed(run)) return;
      this.timing.mark("tts_request");
      const audio = await this.deps.synthesize(reply, run.signal, this.timing.id);
      if (!this.allowed(run)) return;
      this.publish("patient-speaking", "");
      if (!this.allowed(run)) return;
      await this.deps.play(audio, run.signal, this.timing);
      if (this.allowed(run)) this.listen(run);
    } catch (cause) { this.fail(run, cause); }
  }
  /** Interrupt playback, not the canonical chat request. Restart with fresh cancellation scope. */
  interrupt() {
    if (this.state.phase !== "patient-speaking" || !this.run) return;
    this.endRun();
    this.run = new AbortController();
    this.listen(this.run);
  }
}
