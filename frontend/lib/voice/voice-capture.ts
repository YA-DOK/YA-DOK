import { TurnVad, type VadEvent } from "./voice-vad";

/** One microphone turn; caller must cancel on session changes/unmount. */
export function startVoiceCapture(
  onEvent: (event: VadEvent) => void, onError: (error: unknown) => void,
  onFrame?: (samples: Float32Array) => void,
  diagnose?: (field: string, value: string) => void,
) {
  let stopped=false;
  let stream: MediaStream | undefined;
  let context: AudioContext | undefined;
  let source: MediaStreamAudioSourceNode | undefined;
  let node: AudioWorkletNode | undefined;
  let vad: TurnVad | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const stop=() => {
    if (stopped) return;
    stopped=true;
    if (timer !== undefined) clearTimeout(timer);
    vad?.cancel();
    if (node) { node.port.onmessage=null; node.port.close(); node.disconnect(); }
    source?.disconnect();
    stream?.getTracks().forEach(track=>track.stop());
    if (context && context.state!=="closed") void context.close().catch(()=>{});
  };
  const fail=(error: unknown) => { if (!stopped) { stop(); onError(error); } };
  void (async()=>{
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === "undefined") throw new Error("Microphone capture is not supported here");
      // Create/resume in the original user gesture, before awaiting permission.
      try { context = new AudioContext({sampleRate:16000}); }
      catch (cause) {
        if (!(cause instanceof DOMException) || cause.name !== "NotSupportedError") throw cause;
        context = new AudioContext();
      }
      await context.resume();
      if (stopped) return;
      const acquired=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
      if (stopped) { acquired.getTracks().forEach(track=>track.stop()); return; }
      stream=acquired;
      if (diagnose) {
        const settings = stream.getAudioTracks()[0]?.getSettings?.() ?? {};
        diagnose("microphone", JSON.stringify({contextRate:context.sampleRate, trackRate:settings.sampleRate,
          channels:settings.channelCount, echoCancellation:settings.echoCancellation,
          noiseSuppression:settings.noiseSuppression, autoGainControl:settings.autoGainControl}));
      }
      vad=new TurnVad(context.sampleRate, onFrame);
      await context.audioWorklet.addModule("/voice/pcm-worklet.js");
      if (stopped) return;
      source=context.createMediaStreamSource(stream);
      node=new AudioWorkletNode(context,"yadok-pcm-capture",{numberOfInputs:1,numberOfOutputs:1,outputChannelCount:[1],channelCount:1,channelCountMode:"explicit"});
      node.port.onmessage=(message: MessageEvent<Float32Array>)=>{
        if (stopped) return;
        try {
          const event=vad?.push(message.data);
          if (!event) return;
          if (event.kind==="audio" || event.kind==="timeout") stop();
          onEvent(event);
        } catch(error) { fail(error); }
      };
      node.onprocessorerror=()=>fail(new Error("Audio processor stopped"));
      for (const track of stream.getAudioTracks()) track.addEventListener("ended",()=>fail(new Error("Microphone disconnected")),{once:true});
      source.connect(node); node.connect(context.destination);
      // Wall-clock ceiling even if worklet stops delivering frames.
      timer=setTimeout(()=>{if (!stopped) {stop(); onEvent({kind:"timeout"});}},33000);
      onEvent({kind:"waiting"});
    } catch(error) { fail(error); }
  })();
  return stop;
}
