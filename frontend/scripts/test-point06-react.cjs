// Real Next/React preview and Supabase client session, with an isolated local identity/API fixture.
// Reuse the measured synthetic age reply when available; otherwise generate a test tone.
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const http = require("node:http"), crypto = require("node:crypto"), assert = require("node:assert/strict");
const {spawn, execFileSync} = require("node:child_process");
const {createServerClient} = require("@supabase/ssr");
const root = path.resolve(__dirname, "..");
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(operation, label, ms=30000) {
  const end=Date.now()+ms;
  while(Date.now()<end) {
    const value=await operation();
    if(value) return value;
    await delay(100);
  }
  throw Error(label);
}
async function run() {
  const mode = process.argv.includes("--test-mode") ? "test" : "training";
  const recording=path.join(root,"../backend/.pytest_cache/point06-closure-audio/age-2.mp3");
  const reusedCapturedAudio=fs.existsSync(recording);
  const clip=reusedCapturedAudio ? fs.readFileSync(recording) : execFileSync("ffmpeg",[
    "-loglevel","error","-f","lavfi","-i","sine=frequency=300:duration=2","-b:a","128k","-f","mp3","pipe:1"]);
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),"point06-ui-"));
  const owner=crypto.randomUUID(), sid=crypto.randomUUID(), password=crypto.randomUUID();
  const user={id:owner, aud:"authenticated", role:"authenticated", email:"synthetic@fixture.invalid", user_metadata:{full_name:"Synthetic Student"},app_metadata:{}};
  const expiry=Math.floor(Date.now()/1000)+3600;
  const enc = o=>Buffer.from(JSON.stringify(o)).toString("base64url");
  const claims=enc({alg:"HS256",typ:"JWT"})+"."+enc({sub:owner,role:"authenticated",aud:"authenticated",exp:expiry});
  const token=claims+"."+crypto.createHmac("sha256",crypto.randomBytes(32)).update(claims).digest("base64url");
  const session={access_token:token,refresh_token:crypto.randomUUID(),token_type:"bearer",expires_in:3600,expires_at:expiry,user};
  const counts={login:0,user:0,batch:0,tokens:0,messages:0,tts:0};
  let stored=[],ui,chrome,ws,origin;
  const api=http.createServer(async(req,res)=>{
    if(req.headers.origin && req.headers.origin!==origin) {res.writeHead(403).end();return;}
    res.setHeader("Access-Control-Allow-Origin",origin||"null");
    res.setHeader("Access-Control-Allow-Methods","GET,POST,OPTIONS");
    res.setHeader("Access-Control-Allow-Headers",req.headers["access-control-request-headers"]||"*");
    if(req.method==="OPTIONS"){res.writeHead(204).end();return;}
    const parts=[];for await (const p of req) parts.push(p);
    const json=(data,status=200)=>{res.writeHead(status,{"Content-Type":"application/json"});res.end(JSON.stringify(data));};
    const url=req.url.split("?")[0];
    if(url==="/auth/v1/token"){
      const data=JSON.parse(Buffer.concat(parts));
      if(data.password!==password || data.email!==user.email)return json({},401);
      counts.login++;return json(session);
    }
    if(req.headers.authorization!=="Bearer "+token)return json({},401);
    if(url==="/auth/v1/user"){counts.user++;return json(user);}
    if(url.endsWith("/from-case"))return json({session_id:sid,case_code:"SYN-PED-RESP-001",case_version_id:owner,mode,events:[],current_phase:"history_taking",is_paused:false,is_completed:false});
    if(!url.startsWith("/api/v1/simulation/sessions/"+sid+"/"))return json({},404);
    if(url.endsWith("/messages")){
      if(req.method==="GET")return json(stored);
      const payload=JSON.parse(Buffer.concat(parts));
      if(payload.content!=="بنتك عندها كام شهر؟")return json({},422);
      const reply="عندها 18 شهر.";
      counts.messages++;stored=[{role:"student",content:payload.content},{role:"patient",content:reply}].map(o=>({...o,client_message_id:payload.client_message_id}));
      return json({...payload,session_id:sid,reply});
    }
    if(req.headers["x-yadok-voice-consent"]!=="1")return json({},403);
    if(url.endsWith("/realtime-token")){counts.tokens++;return json({},503);}
    if(url.endsWith("/transcribe")){counts.batch++;return json({text:"بنتك عندها كام شهر؟",model:"scribe_v2_medical"});}
    if(url.endsWith("/speak")){
      const data=JSON.parse(Buffer.concat(parts));
      if(data.client_message_id!==stored[0]?.client_message_id || data.content!==stored[0]?.content)return json({},404);
      counts.tts++;res.writeHead(200,{"Content-Type":"audio/mpeg"});res.end(clip);return;
    }
    return json({},404);
  });
  try {
    await new Promise(ok=>api.listen(0,"127.0.0.1",ok));
    const base="http://127.0.0.1:"+api.address().port;
    const cookies=[];
    const auth=createServerClient(base,"fixture",{cookies:{getAll:()=>cookies,setAll:rows=>cookies.push(...rows)}});
    assert.equal((await auth.auth.signInWithPassword({email:user.email,password})).error,null);
    const probe=http.createServer();await new Promise(ok=>probe.listen(0,"127.0.0.1",ok));
    const port=probe.address().port;await new Promise(ok=>probe.close(ok));origin="http://127.0.0.1:"+port;
    // Copy application sources only; separate Next cache and no project dotenv.
    for(const entry of ["app","lib","components","public","proxy.ts","tsconfig.json","package.json","next.config.ts","postcss.config.mjs"]){
      const src=path.join(root,entry);if(fs.existsSync(src))fs.cpSync(src,path.join(temp,entry),{recursive:true});
    }
    fs.symlinkSync(path.join(root,"node_modules"),path.join(temp,"node_modules"),"junction");
    ui=spawn(process.execPath,[path.join(root,"node_modules/next/dist/bin/next"),"dev","--webpack","-H","127.0.0.1","-p",String(port)],{cwd:temp,windowsHide:true,stdio:"ignore",env:{...process.env,NEXT_TELEMETRY_DISABLED:"1",NEXT_PUBLIC_API_URL:base,NEXT_PUBLIC_SUPABASE_URL:base,NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY:"fixture"}});
    const page=origin+"/simulation/preview?case=SYN-PED-RESP-001&mode="+mode;
    await until(async()=>{try{return (await fetch(page)).ok;}catch{return false;}},"Next preview startup",120000);
    const wav=path.join(temp,"mic.wav"),profile=path.join(temp,"chrome");
    execFileSync("ffmpeg",["-loglevel","error","-f","lavfi","-i","sine=frequency=420:duration=1","-af","adelay=900,apad=pad_dur=4","-ar","44100","-ac","1",wav]);
    chrome=spawn(process.env.CHROME_BIN||"C:/Program Files/Google/Chrome/Application/chrome.exe",["--headless=new","--mute-audio","--disable-background-networking","--disable-sync","--no-first-run","--remote-debugging-port=0","--user-data-dir="+profile,"--autoplay-policy=no-user-gesture-required","--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream","--use-file-for-fake-audio-capture="+wav,"about:blank"],{windowsHide:true,stdio:"ignore"});
    const dev=path.join(profile,"DevToolsActivePort");
    await until(()=>fs.existsSync(dev),"Chrome startup");
    const tabs=await (await fetch("http://127.0.0.1:"+fs.readFileSync(dev,"utf8").split(/\r?\n/)[0]+"/json/list")).json();
    ws=new WebSocket(tabs.find(t=>t.type==="page").webSocketDebuggerUrl);
    await new Promise(ok=>ws.addEventListener("open",ok,{once:true}));
    let seq=0; const pending=new Map();
    ws.onmessage=e=>{const r=JSON.parse(e.data);if(pending.has(r.id)){pending.get(r.id)(r);pending.delete(r.id);}};
    const call=(method,params)=>new Promise(ok=>{const id=++seq;pending.set(id,ok);ws.send(JSON.stringify({method,params,id}));});
    for(const {name,value} of cookies)await call("Network.setCookie",{name,value,url:origin,path:"/"});
    await call("Page.navigate",{url:page});
    const evaluate=async expression=>(await call("Runtime.evaluate",{expression,returnByValue:true})).result?.result?.value;
    const click=selector=>until(()=>evaluate("(()=>{const e=document.querySelector("+JSON.stringify(selector)+");if(!e||e.disabled)return false;e.click();return true})()"),"UI control "+selector);
    await click('[aria-controls="point06-voice-panel"]');
    assert.ok(await evaluate("(()=>{window.patientPlays=0;window.voiceRates=[];const play=HTMLMediaElement.prototype.play;HTMLMediaElement.prototype.play=function(){if(this.src.startsWith('blob:'))this.addEventListener('playing',()=>{window.patientPlays++;window.voiceRates.push([this.playbackRate,this.preservesPitch])},{once:true});return play.call(this)};return true})()"));
    await click('#point06-voice-panel input[type=checkbox]');
    assert.equal(await evaluate("document.querySelector('#point06-diagnostics-opt-in').checked"),false);
    await click('#point06-diagnostics-opt-in');
    await click('#point06-voice-panel button.point06-voice-primary');
    await until(()=>evaluate("window.patientPlays>0"),"original native playing").catch(async err=>{
      console.log(JSON.stringify({counts,phase:await evaluate("document.querySelector('[data-phase]')?.dataset.phase")}));
      throw err;
    });
    await delay(300);
    assert.ok(await evaluate("document.querySelector('#point06-transcript-diagnostics')?.textContent.includes('batch draftبنتك عندها كام شهر؟')"));
    assert.ok(await evaluate("document.querySelector('#point06-transcript-diagnostics')?.textContent.includes('batch model reported by backendscribe_v2_medical')"));

    assert.ok(await evaluate("document.querySelector('#point06-transcript-diagnostics')?.textContent.includes('submitted questionبنتك عندها كام شهر؟')"));
    await click('[title="Chat History"]');
    await click('.point06-replay-button');
    await until(()=>evaluate("window.patientPlays>1"),"native replay playing");
    assert.deepEqual(await evaluate("window.voiceRates"),[[0.9,true],[0.9,true]]);
    assert.equal(counts.tokens,0);assert.equal(counts.login,1);assert.ok(counts.user>0);assert.equal(counts.batch,1);assert.equal(counts.messages,1);assert.equal(counts.tts,1);
    console.log(JSON.stringify({mode,realReactReplay:true,localIdentity:true,reusedCapturedAudio,counts}));
  }finally{
    ws?.close();for(const child of [chrome,ui])if(child?.pid && child.exitCode===null){try{execFileSync("taskkill",["/PID",String(child.pid),"/T","/F"],{stdio:"ignore"});}catch{}}
    api.closeAllConnections();api.close();
    const link=path.join(temp,"node_modules");if(fs.existsSync(link))fs.unlinkSync(link);
    fs.rmSync(temp,{recursive:true,force:true,maxRetries:8,retryDelay:150});
  }
}
run().catch(e=>{console.error(e.message);process.exitCode=1;});
