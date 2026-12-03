type Stage = "partial_transcript" | "end_of_speech" | "committed_transcript" | "batch_fallback" |
  "f04_start" | "f04_validated_committed" | "tts_request" | "first_audio_byte" |
  "playing" | "download_complete" | "replay" | "replay_playing" | "buffered_fallback" |
  "batch_stt" | "review_capture_limit";

export class VoiceTiming {
  private stages = new Map<Stage, number>();
  constructor(readonly id: string = crypto.randomUUID()) {}

  mark(stage: Stage, at = performance.now()) {
    if (this.stages.has(stage)) return;
    this.stages.set(stage, at);
    const end = this.stages.get("end_of_speech");
    console.info("[YA-DOK voice]", {turn_id:this.id, stage, at_ms:Math.round(at),
      ...(end !== undefined ? {since_end_of_speech_ms:Math.round(at - end)} : {})});
  }
}
