"""ElevenLabs adapter for already-validated simulated patient replies."""
import asyncio
import re

import httpx
from fastapi import HTTPException

MODEL = "eleven_v4_turbo"
OUTPUT_FORMAT = "mp3_44100_128"
MAX_AUDIO_BYTES = 4 * 1024 * 1024



# Egyptian spoken rendering for unambiguous integer + unit phrases only.
_SPOKEN_SMALL = ('صِفْر', 'واحِد', 'اِتْنِين', 'تَلات', 'أَرْبَع', 'خَمْس', 'سِتّ', 'سَبْع', 'تَمان', 'تِسْع')
_SPOKEN_TEENS = ('عَشَرَة', 'حِداشَر', 'اِتْناشَر', 'تِلْتاشَر', 'أَرْبَعْتاشَر', 'خَمَسْتاشَر', 'سِتّاشَر', 'سَبَعْتاشَر', 'تَمَنْتاشَر', 'تِسَعْتاشَر')
_SPOKEN_TENS = ('', '', 'عِشْرِين', 'تَلاتِين', 'أَرْبَعِين', 'خَمْسِين', 'سِتِّين', 'سَبْعِين', 'تَمانِين', 'تِسْعِين')
_SPOKEN_ONES = ('', 'واحِد', 'اِتْنِين', 'تَلاتَة', 'أَرْبَعَة', 'خَمْسَة', 'سِتَّة', 'سَبْعَة', 'تَمانْيَة', 'تِسْعَة')


def _spoken_integer(raw: str) -> str:
    value = int(raw)
    if not 3 <= value <= 99:
        return raw
    if value < 10:
        return _SPOKEN_SMALL[value]
    if value < 20:
        return _SPOKEN_TEENS[value - 10]
    tens, ones = divmod(value, 10)
    return (_SPOKEN_ONES[ones] + " وَ" if ones else "") + _SPOKEN_TENS[tens]


_VOWELS = re.compile("[\u064b-\u0652]")
_SPEECH_UNITS = {
    "درجة": "دَرَجَة", "ساعة": "ساعَة", "يوم": "يُوم", "أيام": "أَيّام",
    "ايام": "اَيّام", "شهر": "شَهْر", "دقيقة": "دَقِيقَة", "دقايق": "دَقايِق",
    "دقائق": "دَقائِق", "حفاضات": "حَفّاضات", "شهور": "شُهور", "ساعات": "ساعات",
}
_SPEECH_PHRASES = {
    "تسعة وتلاتين درجة": "تِسْعَة وَتَلاتِين دَرَجَة",
    "تلات أيام": "تَلات أَيّام", "تمنتاشر شهر": "تَمَنْتاشَر شَهْر",
    "مش فاكرة": "مِش فاكْرَة", "مش عارفة": "مِش عارْفَة",
    "نفسها أسرع": "نَفَسْها أَسْرَع", "بتاخد نفسها": "بِتاخُد نَفَسْها",
    "أعلى حرارة قستها كانت": "أَعْلَى حَرَارَة قِسْتَها كانِت",
    "حرارتها كانت": "حَرارْتَها كانِت", "السخونية بقالها": "السُّخُونِيَّة بَقالْها",
    "والسخونية بقالها": "وَالسُّخُونِيَّة بَقالْها", "بقالها": "بَقالْها",
    "السخونية": "السُّخُونِيَّة", "سخونية": "سُخُونِيَّة", "بتتنفس": "بِتِتْنَفِّس",
    "نفسها بقى أسرع": "نَفَسْها بَقَى أَسْرَع", "نفسها بقى سريع": "نَفَسْها بَقَى سَرِيع",
    "نفسها سريع": "نَفَسْها سَرِيع", "نفسها قصير": "نَفَسْها قُصَيَّر",
    "الكحة": "الكُحَّة", "كحة": "كُحَّة", "الكحه": "الكُحَّه", "كحه": "كُحَّه",
    "باراسيتامول": "باراسِيتامُول", "الباراسيتامول": "الباراسِيتامُول",
    "من حوالي": "مِن حَوالِي", "من امبارح": "مِن اِمْبارِح",
    "زي ما قلت لحضرتك": "زَيّ ما قُلْت لِحَضْرَتَك",
    "يا دكتور": "يا دُكْتُور", "يا دكتورة": "يا دُكْتُورَة",
    "اتفضلي": "اِتْفَضَّلِي", "اتفضل": "اِتْفَضَّل",
}
_PHRASES = re.compile(r"(?<![\w\u064b-\u0652])(?:" + "|".join(
    re.escape(key) for key in sorted(_SPEECH_PHRASES, key=len, reverse=True)
) + r")(?![\w\u064b-\u0652])")
_UNITS = re.compile(r"(\s+)(" + "|".join(_SPEECH_UNITS) + r")(?!\w)")
_TEMPERATURE = re.compile(r"(?:السخونية|سخونية|الحرارة|حرارتها|حرارته|حرارة قستها)(?:\s+(?:كانت|وصلت|لحد|بقت))*\s*(?:لـ?)?\s*$")
_NUMBER = re.compile(r"[0-9٠-٩]+")

# Disambiguate a mother's observations from other senses of the same words
# (wanting something, a blood draw). Preserve the author's connectors and qualifiers.
_BREATH = re.compile(r"(?<!\w)(و?)(نفسها)(?=\s+(?:(?:بقى|كان|بقي|بقا)\s+)?(?:سريع|أسرع|اسرع|تقيل|عالي|مسموع)(?!\w))")
_RIBS = re.compile(r"(?<!\w)(و?)(سحب|شد)(\s+(?:(?:خفيف|بسيط|شوية)\s+)?(?:تحت|بين)\s+)الضلوع(?!\w)")
_WITH_EACH_BREATH = re.compile(r"(?<!\w)(مع\s+كل\s+)نفس(?!\w)")
_UNCERTAIN = re.compile(r"(?<!\w)(و?)مش(\s+)متأكدة(?=\s+(?:إذا|إن|ان|من|هي|هو|دي)(?!\w))")
_FEVER_CLAUSE = re.compile(r"\s+و(?:بتنزل|بتعلى|السخونية\s+بقالها)(?!\w)")

def _render_numbers(text: str) -> str:
    # Match complete digit runs. Only render when both boundaries describe a plain integer.
    def render(match):
        raw = match.group()
        if len(raw) > 2 or not 3 <= int(raw) <= 99:
            return raw
        left, right = text[:match.start()], text[match.end():]
        if re.search(r"[\d.,٫٬/+\-−–—]\s*$", left) or re.match(r"\s*[/+\-−–—]|[.,٫٬]\d", right):
            return raw
        if re.search(r"\d\s*(?:إلى|الى|لـ?|to)\s*$", left):
            return raw
        temperature = bool(_TEMPERATURE.search(left)) and 30 <= int(raw) <= 45
        unit = _UNITS.match(right)
        if left and re.match(r"\w", left[-1]) and not temperature:
            return raw
        if not unit and (not temperature or not (re.match(r"^\s*(?:[.،,!?؟]|$)", right) or _FEVER_CLAUSE.match(right))):
            return raw
        return (" " if left.endswith(("ل", "ـ")) else "") + _spoken_integer(raw)

    # Mark a unit only when its own number was successfully rendered.
    chunks = []
    end = 0
    for match in _NUMBER.finditer(text):
        chunks.append(text[end:match.start()])
        spoken = render(match)
        chunks.append(spoken)
        end = match.end()
        unit = _UNITS.match(text[end:]) if spoken != match.group() else None
        if unit:
            chunks.extend((unit[1], _SPEECH_UNITS[unit[2]]))
            end += unit.end()
        if spoken != match.group() and (not unit or unit[2] == "درجة") and _TEMPERATURE.search(text[:match.start()]) and _FEVER_CLAUSE.match(text[end:]):
            chunks.append("،")
    return "".join(chunks) + text[end:]


# Used only after the route matches the question to the committed request fingerprint.
# An isolated numeric reply to another or compound question has no assumed unit.
_TEMPERATURE_QUESTION = re.compile(
    r"(?:(?:الحرارة|الحراره|حرارتها|حرارته|السخونية|السخونيه)\s+(?:كانت\s+|وصلت\s+)?ل?كام"
    r"|(?:what(?: was| is)|what['’]s)\s+(?:(?:her|his|the)\s+)?(?:temperature|temp))[\s?؟.!]*", re.IGNORECASE)


def is_temperature_question(verified_question: str) -> bool:
    return bool(_TEMPERATURE_QUESTION.fullmatch(verified_question.strip()))


def prepare_tts_text(text: str, *, temperature_answer: bool = False) -> str:
    """Speech-only, bounded lexical rules followed by contextual integer rendering."""
    if temperature_answer:
        bare = re.fullmatch(r"([0-9٠-٩]{2})([.،!]?)", text)
        if bare and 30 <= int(bare[1]) <= 45:
            return _spoken_integer(bare[1]) + bare[2]
    rendered = _render_numbers(text)
    marked = _PHRASES.sub(lambda m: _SPEECH_PHRASES[m.group()], rendered)
    marked = _BREATH.sub(r"\1نَفَسْها", marked)
    marked = _RIBS.sub(lambda m: m[1] + ("سَحْب" if m[2] == "سحب" else "شَدّ") + m[3] + "الضُّلوع", marked)
    marked = _WITH_EACH_BREATH.sub(r"\1نَفَس", marked)
    marked = _UNCERTAIN.sub(r"\1مِش\2مِتأكْدَة", marked)
    return marked if _VOWELS.sub("", marked) == _VOWELS.sub("", rendered) else rendered


async def synthesize(client: httpx.AsyncClient, api_key: str, voice_id: str, text: str, *,
                     temperature_answer: bool = False) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", voice_id):
        raise HTTPException(503, "Patient voice is not configured.")
    if not text.strip() or len(text) > 650:
        raise HTTPException(422, "Invalid saved patient reply.")

    async def fetch_audio():
        async with client.stream(
            "POST",
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            params={"output_format": OUTPUT_FORMAT},
            headers={"xi-api-key": api_key, "Accept": "audio/mpeg"},
            json={"text": prepare_tts_text(text, temperature_answer=temperature_answer), "model_id": MODEL, "voice_settings": {"speed": 0.85}},
            timeout=httpx.Timeout(20.0, connect=3.0),
        ) as response:
            if response.status_code == 429:
                raise HTTPException(429, "Patient voice rate limit reached.")
            if not response.is_success:
                raise HTTPException(503, "Patient voice is temporarily unavailable.")
            mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if mime != "audio/mpeg":
                raise HTTPException(502, "Invalid patient audio response.")
            audio = bytearray()
            async for chunk in response.aiter_bytes():
                if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                    raise HTTPException(502, "Patient audio response is too large.")
                audio.extend(chunk)
            if not audio:
                raise HTTPException(502, "Empty patient audio response.")
            return bytes(audio)

    try:
        return await asyncio.wait_for(fetch_audio(), timeout=25.0)
    except (httpx.RequestError, TimeoutError):
        raise HTTPException(503, "Patient voice is temporarily unavailable.") from None


# Opt-in streaming path; the original buffered endpoint remains available.
from time import monotonic

from anyio import CancelScope
from fastapi.responses import StreamingResponse


async def _close_tts_upstream(response: httpx.Response) -> None:
    with CancelScope(shield=True):
        await response.aclose()


class _PatientAudioStream(StreamingResponse):
    def __init__(self, upstream, content):
        self.upstream = upstream
        super().__init__(
            content,
            media_type="audio/mpeg",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Also close on disconnect before the body iterator starts.
            await _close_tts_upstream(self.upstream)


async def synthesize_stream(client: httpx.AsyncClient, api_key: str, voice_id: str, text: str, *,
                            temperature_answer: bool = False) -> StreamingResponse:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", voice_id):
        raise HTTPException(503, "Patient voice is not configured.")
    if not text.strip() or len(text) > 650:
        raise HTTPException(422, "Invalid saved patient reply.")

    deadline = monotonic() + 25.0
    upstream = None
    handed_off = False

    async def within_deadline(awaitable):
        return await asyncio.wait_for(awaitable, timeout=max(0, deadline - monotonic()))

    try:
        req = client.build_request(
            "POST",
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream",
            params={"output_format": OUTPUT_FORMAT},
            headers={"xi-api-key": api_key, "Accept": "audio/mpeg"},
            json={"text": prepare_tts_text(text, temperature_answer=temperature_answer), "model_id": MODEL, "voice_settings": {"speed": 0.85}},
            timeout=httpx.Timeout(20.0, connect=3.0),
        )
        upstream = await within_deadline(client.send(req, stream=True))
        if upstream.status_code == 429:
            raise HTTPException(429, "Patient voice rate limit reached.")
        if not upstream.is_success:
            raise HTTPException(503, "Patient voice is temporarily unavailable.")
        mime = upstream.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime != "audio/mpeg":
            raise HTTPException(502, "Invalid patient audio response.")
        chunks = upstream.aiter_bytes()
        try:
            first = await within_deadline(anext(chunks))
            while not first:
                first = await within_deadline(anext(chunks))
        except StopAsyncIteration:
            raise HTTPException(502, "Empty patient audio response.") from None
        if len(first) > MAX_AUDIO_BYTES:
            raise HTTPException(502, "Patient audio response is too large.")

        async def body():
            total = len(first)
            try:
                yield first
                while True:
                    try:
                        chunk = await within_deadline(anext(chunks))
                    except StopAsyncIteration:
                        break
                    total += len(chunk)
                    if total > MAX_AUDIO_BYTES:
                        # HTTP headers were already sent: abort, do not send JSON or pretend success.
                        raise RuntimeError("Patient audio exceeded streaming limit")
                    if chunk:
                        yield chunk
            finally:
                await _close_tts_upstream(upstream)

        result = _PatientAudioStream(upstream, body())
        handed_off = True
        return result
    except (httpx.RequestError, TimeoutError):
        raise HTTPException(503, "Patient voice is temporarily unavailable.") from None
    finally:
        if upstream is not None and not handed_off:
            await _close_tts_upstream(upstream)
