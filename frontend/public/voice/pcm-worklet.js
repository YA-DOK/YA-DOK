class YadokPcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = Math.round(sampleRate / 50);
    this.frame = new Float32Array(this.size);
    this.offset = 0;
  }
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (channel) for (const value of channel) {
      this.frame[this.offset++] = value;
      if (this.offset === this.size) {
        this.port.postMessage(this.frame, [this.frame.buffer]);
        this.frame = new Float32Array(this.size);
        this.offset = 0;
      }
    }
    // No audio output: microphone is never played back through the speakers.
    return true;
  }
}
registerProcessor('yadok-pcm-capture', YadokPcmCapture);
