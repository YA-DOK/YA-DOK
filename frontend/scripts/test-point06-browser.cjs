// Real Chromium media APIs, fake microphone and loopback STT/TTS. No credentials.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const {spawn, execFileSync} = require("node:child_process");
const {once} = require("node:events");
const ts = require("typescript");
const {WebSocketServer} = require("next/dist/compiled/ws");
const root = path.resolve(__dirname, "..");

async function check() {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), "yadok-browser-"));
  const wav = path.join(temp, "mic.wav"), mp3 = path.join(temp, "reply.mp3");
  const server = http.createServer();
  const sockets = new WebSocketServer({server, path:"/scribe"});
  let chunks = 0, commits = 0, requests = 0, browser, timer;
  let complete, fail;
  const result = new Promise((ok, bad) => { complete = ok; fail = bad; });
  try {
    execFileSync("ffmpeg", ["-loglevel","error","-f","lavfi","-i","sine=frequency=450:duration=1.4",
      "-af","adelay=700,apad=pad_dur=2","-ac","1","-ar","44100",wav]);
    execFileSync("ffmpeg", ["-loglevel","error","-f","lavfi","-i","sine=frequency=300:duration=3",
      "-ac","1","-ar","44100","-b:a","128k",mp3]);
    const tone = fs.readFileSync(mp3);
    sockets.on("connection", ws => {
      const emit = (type, text) => ws.send(JSON.stringify({message_type:type, text}));
      emit("session_started");
      ws.on("message", message => {
        const data = JSON.parse(message);
        if (data.commit) {
          commits++;
          emit("committed_transcript", "fixture final");
          emit("committed_transcript", "fixture final");
        } else if (++chunks === 1) emit("partial_transcript", "fixture partial");
      });
    });
    server.on("request", (req, res) => {
      const send = (type, body) => { res.setHeader("Content-Type", type); res.end(body); };
      if (req.url === "/") return send("text/html", '<script type="module" src="/fixture.mjs"></script>');
      if (req.url === "/fixture.mjs") return send("text/javascript", fs.readFileSync(path.join(root,"tests/voice-browser.mjs")));
      if (req.url === "/voice/pcm-worklet.js") return send("text/javascript", fs.readFileSync(path.join(root,"public/voice/pcm-worklet.js")));
      if (/^\/voice-(capture|vad|conversation|realtime|playback|timing)$/.test(req.url)) {
        const source = fs.readFileSync(path.join(root, "lib/voice", req.url.slice(1) + ".ts"), "utf8");
        return send("text/javascript", ts.transpileModule(source, {compilerOptions:{
          target:ts.ScriptTarget.ES2020, module:ts.ModuleKind.ESNext}}).outputText);
      }
      if (req.url === "/tone") {
        requests++;
        res.writeHead(200, {"Content-Type":"audio/mpeg"});
        let offset = 0;
        const write = () => {
          if (offset >= tone.length) return res.end();
          res.write(tone.subarray(offset, offset + 8192)); offset += 8192;
          setTimeout(write, 200);
        };
        write(); return;
      }
      if (req.url === "/result") {
        let body = "";
        req.on("data", chunk => { body += chunk; });
        req.on("end", () => { res.end(); complete(JSON.parse(body)); });
        return;
      }
      res.writeHead(404); res.end();
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const chrome = process.env.CHROME_BIN || "C:/Program Files/Google/Chrome/Application/chrome.exe";
    browser = spawn(chrome, ["--headless=new","--disable-background-networking","--disable-sync","--no-first-run",
      "--no-default-browser-check","--mute-audio","--autoplay-policy=no-user-gesture-required",
      "--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream","--use-file-for-fake-audio-capture=" + wav,
      "--user-data-dir=" + path.join(temp,"profile"), "http://127.0.0.1:" + server.address().port],
      {stdio:"ignore", windowsHide:true});
    browser.once("error", fail);
    browser.once("exit", code => fail(Error("Browser exited: " + code)));
    timer = setTimeout(() => fail(Error("Browser media fixture timed out")), 30000);
    const measured = await result;
    assert.ok(!measured.error, measured.error);
    assert.equal(commits, 1); assert.equal(requests, 1); assert.ok(chunks > 1);
    assert.equal(measured.clipBytes, tone.length);
    const m = measured.stages;
    for (const stage of ["partial_transcript","end_of_speech","committed_transcript","f04_start","f04_validated_committed",
      "tts_request","first_audio_byte","playing","download_complete","replay","replay_playing"]) assert.ok(Number.isFinite(m[stage]), stage);
    assert.ok(m.partial_transcript < m.end_of_speech && m.end_of_speech <= m.committed_transcript);
    assert.ok(m.first_audio_byte <= m.playing && m.playing < m.download_complete);
    console.log(JSON.stringify({fixture:"Chromium / synthetic tone / loopback providers", chunks, commits, requests,
      fromEndOfSpeechMs:Object.fromEntries(Object.entries(m).map(([k,v]) => [k, v-m.end_of_speech]))}));
  } finally {
    clearTimeout(timer);
    if (browser && browser.exitCode === null && browser.pid) {
      const exited = once(browser, "exit");
      browser.kill(); await exited;
    }
    sockets.close();
    server.closeAllConnections(); server.close();
    fs.rmSync(temp, {recursive:true, force:true, maxRetries:10, retryDelay:150});
  }
}
check().catch(error => { console.error(error.message); process.exitCode = 1; });
