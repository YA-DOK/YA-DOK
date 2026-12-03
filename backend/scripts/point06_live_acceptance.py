"""One to four explicitly selected synthetic Chrome turns. Requires --live for any provider use.

Each invocation uses a new disposable loopback PostgreSQL cluster, synthetic owner,
browser profile and locally synthesized microphone. No network authentication service.
"""
import argparse
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from test_point06 import postgres

PIN = "553de1c668ef22b0455f96c82067ce1ae7bdddf7223e40d9ed291bba8d298244"
SCENARIOS = ("history", "temperature", "mixed", "mixed_phrase", "fallback", "peak", "age", "wet_only", "peak_batch")
MODULES = ("capture", "conversation", "playback", "realtime", "timing", "vad")


def assets(root, scenarios):
    """OneCore Hoda for Egyptian Arabic, David for the English word. No recorded voices."""
    front = ROOT / "frontend"
    ts = front / "node_modules/typescript/bin/tsc"
    subprocess.run(["node", str(ts), "--target", "ES2020", "--module", "ESNext",
                    "--skipLibCheck", "--outDir", str(root),
                    *(str(front / f"lib/voice/voice-{m}.ts") for m in MODULES)],
                   check=True, cwd=front, stdout=subprocess.DEVNULL)
    prompts = {"history": ["ممكن تحكيلي بنتك مالها؟"],
               "peak_batch": ["أعلى حرارة قستيها كانت كام؟"],
               "wet_only": ["الكحة فيها بلغم؟"],
               "peak": ["الحرارة وصلت كام؟"], "age": ["بنتك عندها كام شهر؟"],
               "temperature": ["الحرارة وصلت كام وبقالها قد إيه؟"],
               "mixed": ["الكحة", "dry", "ولا ببلغم؟"],
               "mixed_phrase": ["بالنسبة للكحة عندها", "is it a dry cough", "ولا فيها بلغم؟"]}
    for scenario in set(scenarios):
        parts = []
        for i, word in enumerate(prompts["temperature" if scenario == "fallback" else scenario]):
            path = root / f"{scenario}{i}.wav"
            voice = "enUS_DavidM" if word.isascii() else "arEG_Hoda"
            ps = r"""
$ErrorActionPreference='Stop'
$s=New-Object -ComObject SAPI.SpVoice
$t=New-Object -ComObject SAPI.SpObjectToken
$t.SetId('HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices\Tokens\MSTTS_V110_'+$env:P06_VOICE)
$s.Voice=$t
$f=New-Object -ComObject SAPI.SpFileStream
$f.Open($env:P06_WAV,3,$false)
$s.AudioOutputStream=$f
[void]$s.Speak($env:P06_TEXT)
$f.Close()
"""
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(ps.encode("utf-16le")).decode()], check=True, capture_output=True,
                           env={**os.environ, "P06_TEXT":word, "P06_WAV":str(path), "P06_VOICE":voice})
            parts.append(path)
        inputs = []
        for p in parts:
            inputs.extend(["-i", str(p)])
        # Trim only segment edges so pauses between bilingual voices cannot close the VAD.
        pause = ",apad=pad_dur=0.14" if scenario == "mixed_phrase" else ""
        filters = [f"[{i}:a]aresample=44100,silenceremove=start_periods=1:start_threshold=-50dB,"
                   f"areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse{pause}[p{i}]"
                   for i in range(len(parts))]
        filters.append("".join(f"[p{i}]" for i in range(len(parts))) +
                       f"concat=n={len(parts)}:v=0:a=1,adelay=3400,apad=pad_dur=4[out]")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", *inputs, "-filter_complex",
                        ";".join(filters), "-map", "[out]", "-ac", "1", "-ar", "44100",
                        str(root / f"{scenario}.wav")], check=True, capture_output=True)


class StageLog(logging.Handler):
    def __init__(self):
        super().__init__()
        self.samples = defaultdict(list)

    def emit(self, record):
        match = re.search(r"stage=(\w+) ms=([\d.]+)", record.getMessage())
        if match:
            self.samples[match[1]].append(float(match[2]))


async def run(args, root, approved, typed):
    from sqlalchemy import text

    from app.api.routes import patient_chat, voice
    from app.api.routes.published_simulation import engine_case_data
    from app.api.routes.simulation import _pg_service
    from app.core.config import settings
    from app.main import lifespan
    from app.models.case import CaseVersion, ClinicalCase

    pg = _pg_service()
    owner = uuid4()
    with pg.session_factory.begin() as db:
        db.execute(text("INSERT INTO profiles (id) VALUES (:id)"), {"id": owner})
        catalog = ClinicalCase(case_code=typed.case_id)
        db.add(catalog)
        db.flush()
        version = CaseVersion(case_id=catalog.id, version_number=1, blueprint=approved, published_at=datetime.now(UTC))
        db.add(version)
        db.flush()
        catalog.published_version_number = 1
        version_id = version.id
    sid = pg.create(str(owner), engine_case_data(typed), str(version_id)).session_id
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(patient_chat.router)
    app.include_router(voice.router)
    bearer = ""
    active = False
    result = None
    route_counts, upstream = Counter(), Counter()
    errors = []
    network = []
    stages = StageLog()
    logger = logging.getLogger("uvicorn.error")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers = [stages]
    settings.supabase_url, settings.supabase_key = "https://fixture.invalid", "synthetic"
    def identity(req):
        ok = active and req.url.host == "fixture.invalid" and req.headers.get("Authorization") == f"Bearer {bearer}"
        return httpx.Response(200 if ok else 401, json={"id":str(owner)} if ok else {})
    def kind(url):
        if url.host == "openrouter.ai" and url.path == "/api/v1/chat/completions":
            return "luna"
        if url.host == "api.elevenlabs.io":
            paths = {"/v1/single-use-token/realtime_scribe":"token", "/v1/speech-to-text":"batch",
                     f"/v1/text-to-speech/{settings.elevenlabs_voice_id}/stream":"tts"}
            if url.path in paths:
                return paths[url.path]
        raise RuntimeError("unexpected provider destination")
    async def count(req):
        endpoint = kind(req.url)
        upstream[endpoint] += 1
        if not active or upstream[endpoint] > (2 if endpoint == "luna" else 1):
            raise RuntimeError("provider request cap reached")
        started = perf_counter()
        async def trace(event, info):
            if event.endswith(".failed") or event in {"connection.connect_tcp.complete", "connection.start_tls.complete",
                    "http11.receive_response_headers.complete", "http2.receive_response_headers.complete"}:
                metric = {"service":endpoint, "event":event, "ms":round((perf_counter()-started)*1000)}
                if event.endswith(".failed"):
                    metric["type"] = type(info.get("exception")).__name__
                network.append(metric)
        req.extensions["trace"] = trace
    async def status(res):
        if not res.is_success:
            entry = {"service":kind(res.request.url), "status":res.status_code}
            try:
                await res.aread()
                detail = res.json().get("detail")
                if isinstance(detail, dict) and re.fullmatch("[a-z_]{1,60}", str(detail.get("status"))):
                    entry["reason"] = detail["status"]
            except (ValueError, TypeError):
                pass
            errors.append(entry)

    @app.middleware("http")
    async def guard(request, call_next):
        if request.headers.get("host") != authority or request.headers.get("origin", origin) != origin:
            return Response(status_code=403)
        if request.method == "POST":
            if not active or request.headers.get("authorization") != "Bearer " + bearer:
                return Response(status_code=403)
            route = request.url.path.split("/")[-1]
            route_counts[route] += 1
            if route_counts[route] > (2 if route == "messages" else 1):
                return Response(status_code=429)
        return await call_next(request)

    @app.get("/")
    def index():
        return HTMLResponse('<script type="module" src="/fixture.mjs"></script>',
                            headers={"Referrer-Policy":"no-referrer","Cache-Control":"no-store"})

    @app.get("/voice/pcm-worklet.js")
    def worklet():
        return FileResponse(ROOT / "frontend/public/voice/pcm-worklet.js", media_type="text/javascript")

    @app.get("/{module}")
    def module_asset(module: str):
        if module == "fixture.mjs":
            return FileResponse(ROOT / "frontend/tests/voice-live.mjs", media_type="text/javascript")
        if module in {f"voice-{m}" for m in MODULES}:
            return FileResponse(root / f"{module}.js", media_type="text/javascript")
        raise HTTPException(404)

    @app.post("/result")
    async def finished(request: Request):
        data = await request.body()
        if len(data) > 8192:
            raise HTTPException(413)
        if result is not None and not result.done():
            result.set_result(json.loads(data))
        return Response(status_code=204)

    @app.post("/sample")
    async def sample(request: Request):
        if not args.listening_dir or upstream["tts"] != 1:
            return Response(status_code=403)
        audio = bytearray()
        async for chunk in request.stream():
            if len(audio) + len(chunk) > 4 * 1024 * 1024:
                return Response(status_code=413)
            audio.extend(chunk)
        args.listening_dir.mkdir(parents=True, exist_ok=True)
        with (args.listening_dir / f"{scenario}-{i+1}.mp3").open("xb") as out:
            out.write(audio)
        return Response(status_code=204)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    authority = f"127.0.0.1:{sock.getsockname()[1]}"
    origin = f"http://{authority}"
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, lifespan="off"))
    totals = []
    async with lifespan(app), httpx.AsyncClient(transport=httpx.MockTransport(identity)) as auth:
        app.state.yadok_auth_http_client = auth
        client = app.state.f04_http_client
        client.event_hooks["request"].append(count)
        client.event_hooks["response"].append(status)
        if args.routing_trial:
            original_post = client.post
            async def sorted_post(url, **kwargs):
                if url == "https://openrouter.ai/api/v1/chat/completions":
                    payload = kwargs["json"]
                    policy = payload["provider"]
                    if (payload["model"] != "openai/gpt-6-luna" or not policy["require_parameters"]
                            or not policy["zdr"] or policy["data_collection"] != "deny"):
                        raise RuntimeError("privacy policy mismatch")
                    kwargs["json"] = {**payload, "provider":{**policy, "sort":"latency"}}
                return await original_post(url, **kwargs)
            client.post = sorted_post
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if server_task.done():
                    await server_task
                    raise RuntimeError("loopback startup")
                await asyncio.sleep(.02)
            for i, scenario in enumerate(args.turn):
                bearer = secrets.token_urlsafe(32)
                result = asyncio.get_running_loop().create_future()
                stages.samples.clear()
                upstream.clear()
                route_counts.clear()
                errors.clear()
                network.clear()
                active = True
                print("Starting synthetic turn", i+1, scenario, flush=True)
                # Fragment is never sent in an HTTP request. Provider credentials stay server-side.
                chrome = await asyncio.create_subprocess_exec(str(args.chrome), "--headless=new", "--disable-background-networking",
                    "--disable-sync","--no-first-run","--no-default-browser-check","--mute-audio",
                    "--autoplay-policy=no-user-gesture-required","--use-fake-device-for-media-stream",
                    "--use-fake-ui-for-media-stream",f"--use-file-for-fake-audio-capture={root / (scenario+'.wav')}",
                    f"--user-data-dir={root / ('profile'+str(i))}",f"{origin}/#{bearer}/{sid}/{scenario}/{int(args.language_trial)}/{args.scribe_trial}/{int(bool(args.listening_dir))}",
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    metrics = await asyncio.wait_for(result, 115)
                except TimeoutError:
                    metrics = {"browserTimeout":True}
                finally:
                    active = False
                    if chrome.returncode is None:
                        chrome.terminate()
                    await asyncio.wait_for(chrome.wait(), 10)
                metrics.update(scenario=scenario, latencyRouting=args.routing_trial,
                               providerCalls=dict(upstream), providerErrors=errors.copy(),
                               stageMs=dict(stages.samples), network=network.copy())
                times = metrics.get("stages", {})
                real_time = (metrics.get("commits") == 1 and metrics.get("chunks", 0) > 1 and
                             metrics.get("partials", 0) > 0 and upstream["batch"] == 0)
                mixed = scenario.startswith("mixed")
                metrics["checks"] = {
                    "input_path": real_time if scenario not in ("fallback","peak_batch") else upstream["batch"] == 1 and upstream["token"] == 0,
                    "recognition": bool(metrics.get("slots")) and all(metrics["slots"]) and (not mixed or metrics.get("latinDry") is True),
                    "reply": (metrics.get("luna") is True or metrics.get("groundedRule") is True) and metrics.get("intent") == "history_question" and
                             metrics.get("answerability") == ("unknown" if mixed else "answered") and
                             (scenario not in {"temperature", "fallback"} or (metrics.get("peak39") and metrics.get("threeDays"))),
                    "streaming": "output_signal" in times and times["output_signal"] < times.get("download_complete", 0),
                    "single_exchange": metrics.get("sends") == 1 and upstream["tts"] == 1 and metrics.get("idempotent") is True,
                    "interrupt_replay": metrics.get("micReacquired") is True and metrics.get("interruptStopped") is True
                                        and not metrics.get("overlap") and "replay_signal" in times,
                }
                if args.scribe_trial != "baseline":
                    metrics["checks"] = {"input_path":real_time, "recognition":metrics.get("exact") is True,
                                         "held_for_review":not metrics.get("sends") and not upstream["tts"]}
                if "playing" in times:
                    metrics["end_to_playing_ms"] = times["playing"] - times["end_of_speech"]
                totals.append(metrics)
                print(json.dumps(metrics, ensure_ascii=True), flush=True)
                if errors and any(e["status"] in (401,402,403,429) for e in errors):
                    break
        finally:
            server.should_exit = True
            await server_task
            sock.close()
    focused = [row["end_to_playing_ms"] for row in totals
               if row["scenario"] != "history" and "end_to_playing_ms" in row]
    p50 = median(focused) if focused else None
    print(json.dumps({"completed_focused_turns":len(focused), "p50_eos_to_playing_ms":p50,
                      "target_ms":4000, "target_met":p50 <= 4000 if focused else None}))
    return (len(totals) == len(args.turn) and all(all(row["checks"].values()) for row in totals)
            and (p50 is None or p50 <= 4000))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--listening-dir", type=Path, help="Save only completed synthetic benchmark clips for local listening")
    parser.add_argument("--scribe-trial", choices=("baseline", "multilingual", "keyterms"), default="baseline",
                        help="Recognition-only v3 trial, without chat, TTS or batch fallback")
    parser.add_argument("--routing-trial", action="store_true",
                        help="Trial same-model latency sorting only in this benchmark process")
    parser.add_argument("--language-trial", action="store_true",
                        help="Compare Arabic primary plus English secondary on the mixed fixture only")
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--turn", nargs="+", choices=SCENARIOS, required=True)
    parser.add_argument("--postgres-bin", type=Path, default=Path("C:/Program Files/PostgreSQL/18/bin"))
    parser.add_argument("--chrome", type=Path, default=Path("C:/Program Files/Google/Chrome/Application/chrome.exe"))
    args = parser.parse_args()
    if len(args.turn) > 4:
        parser.error("At most four turns per invocation")
    os.environ.update(DATABASE_URL="", YA_DOK_F03_RUNTIME="isolated", YA_DOK_F03_STORAGE="postgres")
    from app.core.config import settings
    from app.schemas.case_blueprint import CaseBlueprintV32, publication_issues
    from app.services.case_review import blueprint_hash
    from app.simulation.local_store import LocalSimulationStore

    approved = json.loads(args.case.read_text(encoding="utf-8-sig"))
    if approved.get("case_id") != "SYN-PED-RESP-001" or blueprint_hash(approved) != PIN:
        raise RuntimeError("approved case pin mismatch")
    typed = CaseBlueprintV32.model_validate(approved)
    if publication_issues(typed) or settings.database_url or settings.app_env != "development":
        raise RuntimeError("case or environment check failed")
    if not settings.voice_enabled or settings.elevenlabs_voice_id != "L10lEremDiJfPicq5CPh":
        raise RuntimeError("expected development Yasmine configuration")
    with TemporaryDirectory(prefix="point06-", ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        assets(root, args.turn)
        if not args.live:
            print("Verified case pin and generated synthetic input. No provider calls.")
            return 0
        if not settings.elevenlabs_api_key or not settings.openrouter_api_key:
            raise RuntimeError("provider credential missing")
        with patch.object(LocalSimulationStore.__init__, "__defaults__", (root/"simulation.db",)), \
             postgres(args.postgres_bin, root):
            return 0 if asyncio.run(run(args, root, approved, typed)) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - do not expose exception payloads from paid providers or the database
        # Never display a network URL, provider payload, SQL parameters, or case contents.
        import traceback
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print("Fixture stopped:", type(exc).__name__, Path(frame.filename).name, frame.lineno)
        sys.exit(2)
