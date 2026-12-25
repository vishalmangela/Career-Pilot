"""Speech-to-text: audio handling, voice-activity detection and engine adapters.

A speech adapter is a small class: subclass :class:`SpeechAdapter`, declare ``kind`` and ``capabilities`` and
implement ``transcribe``. The rules are the same as for model adapters (:mod:`cp_gateway.sdk`):

* every request goes through the ``httpx.AsyncClient`` the adapter is given - the caller builds it with
  :func:`cp_gateway.egress.guarded_client`, so the egress policy (local-only mode, private-address rules,
  origin binding) applies to all of them;
* the credential is read from ``cfg.credential`` at call time and sent only in headers;
* failures are raised as :class:`SpeechError` with a normalised ``kind``;
* an adapter stores nothing and logs nothing: audio and text exist only for the duration of the call.

Audio is 16-bit mono PCM. :func:`voice_activity` is a local energy detector, so silence is dropped before
anything is sent to an engine.

None of the hosted engines has been exercised against the real service from this repository. The wire formats
follow the provider documentation named in each adapter's ``docs`` and are checked against local simulators;
``live_verified`` stays False until an authorised run is recorded.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import struct
import sys
import time
import wave
import zlib
from array import array
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx

from .egress import EgressBlocked

MAX_AUDIO_S = 60  # one request carries one utterance; longer audio is sent as consecutive chunks
MAX_AUDIO_BYTES = 6_000_000


class SpeechError(Exception):
    """kind: auth | rate_limit | timeout | unavailable | bad_request | unsupported | blocked | not_installed | bad_output"""

    RETRYABLE = frozenset({"rate_limit", "timeout", "unavailable"})

    def __init__(self, kind: str, detail: str = "", *, engine: str = "", status: int | None = None):
        super().__init__(f"{engine or 'speech engine'}: {kind}{': ' + detail if detail else ''}")
        self.kind, self.detail, self.engine, self.status = kind, detail, engine, status


# ----------------------------------------------------------------------------- audio


@dataclass(frozen=True)
class Audio:
    """16-bit little-endian mono PCM."""

    pcm: bytes = field(repr=False)
    sample_rate: int = 16000

    @classmethod
    def from_wav(cls, data: bytes) -> Audio:
        if len(data) > MAX_AUDIO_BYTES:
            raise SpeechError("bad_request", f"audio is larger than {MAX_AUDIO_BYTES // 1_000_000} MB")
        try:
            with wave.open(io.BytesIO(data), "rb") as w:
                channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
                if w.getcomptype() != "NONE" or width != 2:
                    raise SpeechError("bad_request", "audio must be uncompressed 16-bit PCM WAV")
                if channels not in (1, 2) or not 8000 <= rate <= 48000:
                    raise SpeechError("bad_request", "audio must be mono or stereo at 8-48 kHz")
                raw = w.readframes(frames)
        except (wave.Error, EOFError, struct.error) as e:
            raise SpeechError("bad_request", "not a readable WAV file") from e
        if channels == 2:
            s = _samples(raw)
            raw = _bytes(array("h", ((s[i] + s[i + 1]) // 2 for i in range(0, len(s) - 1, 2))))
        if not raw:
            raise SpeechError("bad_request", "the audio is empty")
        out = cls(raw, rate)
        if out.duration_ms > MAX_AUDIO_S * 1000:
            raise SpeechError("bad_request", f"send at most {MAX_AUDIO_S} seconds of audio per request")
        return out

    @property
    def duration_ms(self) -> int:
        return int(len(self.pcm) / 2 / self.sample_rate * 1000)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.pcm).hexdigest()

    def wav(self) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.sample_rate)
            w.writeframes(self.pcm)
        return buf.getvalue()

    def at_rate(self, rate: int = 16000) -> Audio:
        """Linear-interpolation resample (good enough for speech recognition input)."""
        if rate == self.sample_rate:
            return self
        s = _samples(self.pcm)
        n = max(1, int(len(s) * rate / self.sample_rate))
        step = (len(s) - 1) / max(1, n - 1) if len(s) > 1 else 0.0
        out = array("h", bytes(2 * n))
        for i in range(n):
            x = i * step
            lo = int(x)
            hi = min(lo + 1, len(s) - 1)
            out[i] = int(s[lo] + (s[hi] - s[lo]) * (x - lo))
        return Audio(_bytes(out), rate)

    def slice_ms(self, start_ms: int, end_ms: int) -> Audio:
        a, b = (int(t * self.sample_rate / 1000) * 2 for t in (max(0, start_ms), max(0, end_ms)))
        return Audio(self.pcm[a:b], self.sample_rate)


def _samples(pcm: bytes) -> array:
    a = array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def _bytes(a: array) -> bytes:
    if sys.byteorder == "big":
        a = array("h", a)
        a.byteswap()
    return a.tobytes()


@dataclass
class Vad:
    speech: bool
    speech_ms: int
    segments: list[tuple[int, int]]
    noise_floor: float
    peak_rms: float
    snr_db: float | None


def voice_activity(audio: Audio, *, frame_ms: int = 30, min_speech_ms: int = 120, hangover_ms: int = 240,
                   sensitivity: float = 3.0, floor: float = 180.0) -> Vad:
    """Energy-based voice-activity detection with a noise floor estimated from the quietest frames."""
    s = _samples(audio.pcm)
    n = max(1, int(audio.sample_rate * frame_ms / 1000))
    rms = [(sum(x * x for x in s[i:i + n]) / max(1, len(s[i:i + n]))) ** 0.5 for i in range(0, len(s), n)]
    if not rms:
        return Vad(False, 0, [], 0.0, 0.0, None)
    quiet = sorted(rms)[: max(1, len(rms) // 10)]
    noise = sum(quiet) / len(quiet)
    threshold = max(noise * sensitivity, floor)
    segments: list[list[int]] = []
    hang = max(1, hangover_ms // frame_ms)
    last_voiced = -10 ** 9
    for i, v in enumerate(rms):
        if v >= threshold:
            if segments and i - last_voiced <= hang:
                segments[-1][1] = (i + 1) * frame_ms
            else:
                segments.append([i * frame_ms, (i + 1) * frame_ms])
            last_voiced = i
    kept = [(a, min(b, audio.duration_ms)) for a, b in segments if b - a >= min_speech_ms]
    voiced = [v for v in rms if v >= threshold]
    peak = max(rms)
    snr = None if not voiced or noise <= 0 else round(20 * _log10((sum(voiced) / len(voiced)) / max(noise, 1.0)), 1)
    return Vad(bool(kept), sum(b - a for a, b in kept), kept, round(noise, 1), round(peak, 1), snr)


def _log10(x: float) -> float:
    import math

    return math.log10(max(x, 1e-9))


def trim_to_speech(audio: Audio, vad: Vad, *, pad_ms: int = 150) -> Audio:
    """Drop leading and trailing non-speech (less to send, less to wait for)."""
    if not vad.segments:
        return audio
    return audio.slice_ms(vad.segments[0][0] - pad_ms, vad.segments[-1][1] + pad_ms)


# ----------------------------------------------------------------------------- neutral types

# The candidate chooses one of these; each engine gets the code it documents.
LANGUAGES: dict[str, dict[str, Any]] = {
    "en": {"label": "English", "bcp47": "en-US", "iso": "en", "alternatives": []},
    "en-IN": {"label": "English (India)", "bcp47": "en-IN", "iso": "en", "alternatives": []},
    "hi": {"label": "Hindi", "bcp47": "hi-IN", "iso": "hi", "alternatives": []},
    "mr": {"label": "Marathi", "bcp47": "mr-IN", "iso": "mr", "alternatives": []},
    "hinglish": {"label": "Hinglish (Hindi with English)", "bcp47": "hi-IN", "iso": "hi", "alternatives": ["en-IN"]},
}


def language_code(language: str, form: str = "bcp47") -> str:
    lang = LANGUAGES.get(language)
    if lang:
        return str(lang[form])
    if form == "iso":
        return language.split("-")[0].lower()
    return language


@dataclass(frozen=True)
class SpeechConfig:
    name: str
    kind: str
    endpoint: str | None = None
    credential: str | None = field(default=None, repr=False)
    region: str | None = None
    model: str | None = None
    timeout_s: float = 20.0
    privacy: str = "public_cloud"  # local | private_cloud | public_cloud
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Segment:
    text: str
    start_ms: int
    end_ms: int
    speaker: str | None = None
    confidence: float | None = None


@dataclass
class Transcript:
    text: str
    language: str
    engine: str
    kind: str
    segments: list[Segment] = field(default_factory=list)
    interim: list[str] = field(default_factory=list)  # partial hypotheses, when the engine returns them
    confidence: float | None = None
    recognised: bool = True  # False when a simulator returned a fixture's declared text
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SpeechCapabilities:
    interim: bool = False  # partial hypotheses while audio is still arriving
    word_times: bool = False
    diarization: bool = False  # speaker labels on words/segments
    vocabulary_hints: bool = False
    local: bool = False  # runs on this machine: nothing leaves it
    max_audio_s: int = MAX_AUDIO_S
    languages: tuple[str, ...] = ("en", "en-IN", "hi", "mr", "hinglish")


class SpeechAdapter:
    kind: ClassVar[str] = ""
    label: ClassVar[str] = ""
    capabilities: ClassVar[SpeechCapabilities] = SpeechCapabilities()
    default_endpoint: ClassVar[str | None] = None
    docs: ClassVar[str] = ""
    needs_credential: ClassVar[bool] = True
    notes: ClassVar[str] = ""

    def __init__(self, cfg: SpeechConfig, client: httpx.AsyncClient):
        self.cfg, self.client = cfg, client

    # ------------------------------------------------------------------ to implement
    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        raise SpeechError("unsupported", "transcribe is not implemented", engine=self.cfg.name)

    # ------------------------------------------------------------------ helpers
    @property
    def base(self) -> str:
        url = (self.cfg.endpoint or self.default_endpoint or "").rstrip("/")
        if not url:
            raise SpeechError("bad_request", "no endpoint is configured", engine=self.cfg.name)
        return url

    def credential(self) -> str:
        if not self.cfg.credential:
            raise SpeechError("auth", "no credential is configured", engine=self.cfg.name)
        return self.cfg.credential

    async def send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            r = await self.client.request(method, url, timeout=self.cfg.timeout_s, **kw)
        except EgressBlocked as e:
            raise SpeechError("blocked", str(e), engine=self.cfg.name) from e
        except httpx.TimeoutException as e:
            raise SpeechError("timeout", "the engine did not answer in time", engine=self.cfg.name) from e
        except httpx.HTTPError as e:
            raise SpeechError("unavailable", type(e).__name__, engine=self.cfg.name) from e
        if r.status_code >= 400:
            kind = ("auth" if r.status_code in (401, 403) else "rate_limit" if r.status_code == 429 else
                    "timeout" if r.status_code in (408, 504) else "unavailable" if r.status_code >= 500 else "bad_request")
            raise SpeechError(kind, f"HTTP {r.status_code}", engine=self.cfg.name, status=r.status_code)
        return r

    def parse(self, r: httpx.Response) -> dict[str, Any]:
        try:
            data = r.json()
        except ValueError as e:
            raise SpeechError("bad_output", "the engine did not return JSON", engine=self.cfg.name) from e
        if not isinstance(data, dict):
            raise SpeechError("bad_output", "unexpected response shape", engine=self.cfg.name)
        return data

    def result(self, text: str, language: str, **kw: Any) -> Transcript:
        return Transcript(text=" ".join(str(text or "").split()), language=language, engine=self.cfg.name, kind=self.kind, **kw)


def _secs(v: Any) -> int:
    """'1.200s' | 1.2 -> milliseconds."""
    try:
        return int(float(str(v).rstrip("s")) * 1000)
    except (TypeError, ValueError):
        return 0


# ----------------------------------------------------------------------------- adapters


class SandboxSpeech(SpeechAdapter):
    """The project's own simulator. It performs no recognition: it returns the text registered for a fixture."""

    kind, label = "sandbox", "Sandbox simulator"
    capabilities = SpeechCapabilities(interim=True, word_times=True, diarization=False, vocabulary_hints=False)
    needs_credential = False
    notes = "Returns the transcript registered for an audio fixture. For tests and demonstrations only."

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        r = await self.send("POST", f"{self.base}/transcribe", json={
            "audio_sha256": audio.sha256, "duration_ms": audio.duration_ms, "language": language_code(language)})
        d = self.parse(r)
        words = [str(s.get("text", "")) for s in d.get("segments") or []]
        return self.result(d.get("text", ""), language, recognised=bool(d.get("recognised", False)),
                           segments=[Segment(str(s.get("text", "")), int(s.get("start_ms", 0)), int(s.get("end_ms", 0)))
                                     for s in d.get("segments") or []],
                           interim=[" ".join(words[:i]) for i in range(max(1, len(words) // 3), len(words), max(1, len(words) // 3))])


class WhisperApi(SpeechAdapter):
    """OpenAI's transcription endpoint, and any server that implements the same route (for example a
    self-hosted faster-whisper or whisper.cpp server)."""

    kind, label = "whisper", "Whisper (OpenAI-compatible transcription API)"
    capabilities = SpeechCapabilities(word_times=True, vocabulary_hints=True)
    default_endpoint = "https://api.openai.com/v1"
    docs = "https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create"
    notes = "Final results only. Use a local endpoint (privacy: local) for an offline Whisper server."

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        # OpenAI lists gpt-transcribe as current and whisper-1 as legacy; self-hosted servers keep the whisper name
        model = self.cfg.model or ("gpt-transcribe" if "api.openai.com" in self.base else "whisper-1")
        data: dict[str, Any] = {"model": model, "language": language_code(language, "iso"), "temperature": "0"}
        if model == "whisper-1" or self.cfg.extra.get("verbose"):
            data["response_format"] = "verbose_json"  # the only model family that returns timestamps
        if hints and not model.endswith("-diarize"):
            data["prompt"] = ", ".join(hints)[:800]
        headers = {"authorization": f"Bearer {self.credential()}"} if self.cfg.credential or self.needs_key() else {}
        r = await self.send("POST", f"{self.base}/audio/transcriptions", data=data, headers=headers,
                            files={"file": ("audio.wav", audio.wav(), "audio/wav")})
        d = self.parse(r)
        segs = [Segment(str(s.get("text", "")).strip(), _secs(s.get("start")), _secs(s.get("end")), speaker=s.get("speaker"))
                for s in d.get("segments") or [] if isinstance(s, dict)]
        return self.result(d.get("text", ""), language, segments=segs)

    def needs_key(self) -> bool:
        return self.cfg.privacy != "local"


class FasterWhisperLocal(SpeechAdapter):
    """In-process recognition with the optional ``faster-whisper`` package. Nothing leaves the machine."""

    kind, label = "faster_whisper", "faster-whisper (in-process, offline)"
    capabilities = SpeechCapabilities(word_times=True, vocabulary_hints=True, local=True)
    docs = "https://github.com/SYSTRAN/faster-whisper"
    needs_credential = False
    notes = ("Needs the optional faster-whisper package and a model already on disk (extra.model_dir); models are "
             "never downloaded at run time unless extra.allow_download is true.")
    _models: ClassVar[dict[tuple[str, str], Any]] = {}

    def _model(self) -> Any:
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as e:
            raise SpeechError("not_installed", "the faster-whisper package is not installed on this host", engine=self.cfg.name) from e
        name = self.cfg.model or "small"
        key = (name, str(self.cfg.extra.get("model_dir") or ""))
        if key not in self._models:
            try:
                self._models[key] = WhisperModel(
                    name, device=str(self.cfg.extra.get("device", "cpu")), compute_type=str(self.cfg.extra.get("compute_type", "int8")),
                    download_root=self.cfg.extra.get("model_dir"), local_files_only=not self.cfg.extra.get("allow_download", False))
            except Exception as e:  # noqa: BLE001 - a missing model is a configuration problem, not a crash
                raise SpeechError("not_installed", f"model '{name}' could not be loaded: {type(e).__name__}", engine=self.cfg.name) from e
        return self._models[key]

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        model = self._model()
        a16 = audio.at_rate(16000)

        def run() -> list[Segment]:
            import numpy as np  # type: ignore[import-not-found]  # a dependency of faster-whisper

            samples = np.frombuffer(a16.pcm, dtype=np.int16).astype(np.float32) / 32768.0
            segments, _info = model.transcribe(samples, language=language_code(language, "iso"), beam_size=1, vad_filter=False,
                                               initial_prompt=", ".join(hints or [])[:400] or None)
            return [Segment(s.text.strip(), int(s.start * 1000), int(s.end * 1000)) for s in segments]

        try:
            segs = await asyncio.wait_for(asyncio.to_thread(run), timeout=self.cfg.timeout_s)
        except TimeoutError as e:
            raise SpeechError("timeout", "local recognition took too long", engine=self.cfg.name) from e
        return self.result(" ".join(s.text for s in segs), language, segments=segs)


class AzureSpeech(SpeechAdapter):
    """Azure AI Speech, REST API for short audio (final results only, at most 60 seconds per request)."""

    kind, label = "azure_speech", "Azure AI Speech"
    capabilities = SpeechCapabilities()
    docs = "https://learn.microsoft.com/azure/ai-services/speech-service/rest-speech-to-text-short"
    notes = "Endpoint: https://<resource>.cognitiveservices.azure.com. Interim results need the Speech SDK, which is not used here."

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        a16 = audio.at_rate(16000)  # the documented WAV input is 16 kHz mono PCM
        if self.cfg.endpoint:
            url = f"{self.base}/stt/speech/recognition/conversation/cognitiveservices/v1"
        elif self.cfg.region:
            url = f"https://{self.cfg.region}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1"
        else:
            raise SpeechError("bad_request", "set the resource endpoint or the region", engine=self.cfg.name)
        r = await self.send("POST", url, params={"language": language_code(language), "format": "detailed"}, content=a16.wav(),
                            headers={"Ocp-Apim-Subscription-Key": self.credential(), "Accept": "application/json",
                                     "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000"})
        d = self.parse(r)
        status = d.get("RecognitionStatus")
        if status in ("NoMatch", "InitialSilenceTimeout", "BabbleTimeout"):
            return self.result("", language)
        if status != "Success":
            raise SpeechError("unavailable", f"recognition status {status}", engine=self.cfg.name)
        best = (d.get("NBest") or [{}])[0]
        start = int(int(d.get("Offset") or 0) / 10_000)  # 100-nanosecond units
        text = best.get("Display") or d.get("DisplayText") or ""
        return self.result(text, language, confidence=best.get("Confidence"),
                           segments=[Segment(" ".join(str(text).split()), start, start + int(int(d.get("Duration") or 0) / 10_000))])


class GoogleSpeech(SpeechAdapter):
    """Google Cloud Speech-to-Text v1, synchronous ``speech:recognize``."""

    kind, label = "google_speech", "Google Cloud Speech-to-Text"
    capabilities = SpeechCapabilities(word_times=True, diarization=True, vocabulary_hints=True)
    default_endpoint = "https://speech.googleapis.com"
    docs = "https://docs.cloud.google.com/speech-to-text/docs/reference/rest/v1/speech/recognize"
    notes = "Credential: an OAuth access token (auth: bearer) or an API key (extra.auth = 'api_key')."

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        cfg: dict[str, Any] = {"encoding": "LINEAR16", "sampleRateHertz": audio.sample_rate, "languageCode": language_code(language),
                               "enableWordTimeOffsets": True, "enableAutomaticPunctuation": True}
        alt = (LANGUAGES.get(language) or {}).get("alternatives") or []
        if alt:
            cfg["alternativeLanguageCodes"] = alt[:3]
        if hints:
            cfg["speechContexts"] = [{"phrases": hints[:200]}]
        if diarize:
            cfg["diarizationConfig"] = {"enableSpeakerDiarization": True}
        if self.cfg.model:
            cfg["model"] = self.cfg.model
        key = self.credential()
        headers = {"x-goog-api-key": key} if self.cfg.extra.get("auth") == "api_key" else {"authorization": f"Bearer {key}"}
        r = await self.send("POST", f"{self.base}/v1/speech:recognize", headers=headers,
                            json={"config": cfg, "audio": {"content": base64.b64encode(audio.pcm).decode()}})
        d = self.parse(r)
        texts, segs, conf = [], [], None
        for res in d.get("results") or []:
            alts = res.get("alternatives") or []
            if not alts:
                continue
            best = alts[0]
            if best.get("transcript"):
                texts.append(str(best["transcript"]).strip())
            conf = best.get("confidence", conf)
            for w in best.get("words") or []:
                tag = w.get("speakerLabel") or w.get("speakerTag")
                segs.append(Segment(str(w.get("word", "")), _secs(w.get("startTime")), _secs(w.get("endTime")),
                                    speaker=str(tag) if tag else None, confidence=w.get("confidence")))
        return self.result(" ".join(texts), language, segments=segs, confidence=conf)


class Deepgram(SpeechAdapter):
    """Deepgram pre-recorded transcription (``POST /v1/listen`` with the audio as the request body)."""

    kind, label = "deepgram", "Deepgram"
    capabilities = SpeechCapabilities(word_times=True, diarization=True, vocabulary_hints=True)
    default_endpoint = "https://api.deepgram.com"
    docs = "https://developers.deepgram.com/reference/speech-to-text/listen-pre-recorded"

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        model = self.cfg.model or "nova-3"
        params: list[tuple[str, str]] = [("model", model), ("smart_format", "true"),
                                         ("language", str((self.cfg.extra.get("language_map") or {}).get(language) or language_code(language)))]
        if diarize:
            params.append(("diarize_model", "latest"))
        if hints and model.startswith("nova-3"):  # keyterm prompting is documented for Nova-3 only
            params += [("keyterm", h) for h in hints[:50]]
        r = await self.send("POST", f"{self.base}/v1/listen", params=params, content=audio.wav(),
                            headers={"authorization": f"Token {self.credential()}", "content-type": "audio/wav"})
        d = self.parse(r)
        try:
            best = d["results"]["channels"][0]["alternatives"][0]
        except (KeyError, IndexError, TypeError):
            return self.result("", language)
        segs = [Segment(str(w.get("punctuated_word") or w.get("word", "")), _secs(w.get("start")), _secs(w.get("end")),
                        speaker=None if w.get("speaker") is None else str(w.get("speaker")), confidence=w.get("confidence"))
                for w in best.get("words") or []]
        return self.result(best.get("transcript", ""), language, segments=segs, confidence=best.get("confidence"))


# ---- Amazon Transcribe streaming (event-stream encoding with a chained Signature Version 4)

EVENT_ALGORITHM = "AWS4-HMAC-SHA256-PAYLOAD"  # as used by the AWS SDKs for event signatures
_STREAM_PAYLOAD = "STREAMING-AWS4-HMAC-SHA256-EVENTS"


def es_header(name: str, value: str | bytes | datetime) -> bytes:
    """One event-stream header: string (type 7), byte array (type 6) or timestamp in milliseconds (type 8)."""
    head = bytes([len(name)]) + name.encode()
    if isinstance(value, datetime):
        return head + b"\x08" + struct.pack(">q", int(value.timestamp() * 1000))
    raw = value.encode() if isinstance(value, str) else value
    return head + (b"\x07" if isinstance(value, str) else b"\x06") + struct.pack(">H", len(raw)) + raw


def es_message(headers: bytes, payload: bytes) -> bytes:
    """prelude (total length, headers length) + prelude CRC + headers + payload + message CRC."""
    prelude = struct.pack(">II", 16 + len(headers) + len(payload), len(headers))
    body = prelude + struct.pack(">I", zlib.crc32(prelude)) + headers + payload
    return body + struct.pack(">I", zlib.crc32(body))


def es_decode(data: bytes) -> list[tuple[dict[str, Any], bytes]]:
    """Decode consecutive event-stream messages. Raises ``ValueError`` on a bad length or checksum."""
    out, pos = [], 0
    while pos + 16 <= len(data):
        total, hlen = struct.unpack(">II", data[pos:pos + 8])
        if total < 16 or pos + total > len(data) or hlen > total - 16:
            raise ValueError("bad event-stream length")
        if struct.unpack(">I", data[pos + 8:pos + 12])[0] != zlib.crc32(data[pos:pos + 8]):
            raise ValueError("bad prelude checksum")
        if struct.unpack(">I", data[pos + total - 4:pos + total])[0] != zlib.crc32(data[pos:pos + total - 4]):
            raise ValueError("bad message checksum")
        headers: dict[str, Any] = {}
        h, end = pos + 12, pos + 12 + hlen
        while h < end:
            n = data[h]
            name = data[h + 1:h + 1 + n].decode()
            typ = data[h + 1 + n]
            h += 2 + n
            if typ in (6, 7):
                (ln,) = struct.unpack(">H", data[h:h + 2])
                raw = data[h + 2:h + 2 + ln]
                headers[name] = raw.decode() if typ == 7 else raw
                h += 2 + ln
            elif typ == 8:
                headers[name] = struct.unpack(">q", data[h:h + 8])[0]
                h += 8
            else:
                raise ValueError(f"unsupported header type {typ}")
        out.append((headers, data[end:pos + total - 4]))
        pos += total
    if pos != len(data):
        raise ValueError("trailing bytes after the last event")
    return out


def _aws_key(secret: str, date: str, region: str, service: str) -> bytes:
    k = ("AWS4" + secret).encode()
    for part in (date, region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    return k


def aws_stream_request(*, url: str, region: str, access_key: str, secret_key: str, session_token: str | None, headers: dict[str, str],
                       chunks: list[bytes], now: datetime | None = None, algorithm: str = EVENT_ALGORITHM) -> tuple[dict[str, str], bytes]:
    """Signed headers and the complete event-stream body (audio events followed by the empty end frame)."""
    now = now or datetime.now(UTC)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    parts = urlsplit(url)
    h = {"host": parts.netloc, "x-amz-date": amz_date, "x-amz-content-sha256": _STREAM_PAYLOAD,
         "content-type": "application/vnd.amazon.eventstream", **{k.lower(): v for k, v in headers.items()}}
    if session_token:
        h["x-amz-security-token"] = session_token
    signed = ";".join(sorted(h))
    canonical = "\n".join(["POST", parts.path or "/", "", "".join(f"{k}:{h[k].strip()}\n" for k in sorted(h)), signed, _STREAM_PAYLOAD])
    scope = f"{date}/{region}/transcribe/aws4_request"
    key = _aws_key(secret_key, date, region, "transcribe")
    seed = hmac.new(key, "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]).encode(),
                    hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={seed}"
    body, prior = b"", seed
    for chunk in [*chunks, b""]:
        inner = b"" if not chunk else es_message(
            es_header(":content-type", "application/octet-stream") + es_header(":event-type", "AudioEvent") + es_header(":message-type", "event"), chunk)
        date_header = es_header(":date", now)
        to_sign = "\n".join([algorithm, amz_date, scope, prior, hashlib.sha256(date_header).hexdigest(), hashlib.sha256(inner).hexdigest()])
        sig = hmac.new(key, to_sign.encode(), hashlib.sha256).digest()
        body += es_message(date_header + es_header(":chunk-signature", sig), inner)
        prior = sig.hex()
    return h, body


class AwsTranscribe(SpeechAdapter):
    """Amazon Transcribe streaming (``StartStreamTranscription``) with event-stream encoding."""

    kind, label = "aws_transcribe", "Amazon Transcribe (streaming)"
    capabilities = SpeechCapabilities(interim=True, word_times=True, diarization=True)
    docs = "https://docs.aws.amazon.com/transcribe/latest/dg/streaming-setting-up.html"
    notes = ("Credential: ACCESS_KEY_ID:SECRET_ACCESS_KEY[:SESSION_TOKEN]. The AWS endpoint speaks HTTP/2 only, which needs the "
             "optional h2 package on the API host; without it the request fails as 'unsupported'. One utterance is sent per request.")

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        region = self.cfg.region or "us-east-1"
        cred = self.credential().split(":")
        if len(cred) not in (2, 3):
            raise SpeechError("auth", "the credential must be ACCESS_KEY_ID:SECRET_ACCESS_KEY[:SESSION_TOKEN]", engine=self.cfg.name)
        url = (self.cfg.endpoint or f"https://transcribestreaming.{region}.amazonaws.com").rstrip("/") + "/stream-transcription"
        extra = {"x-amz-target": "com.amazonaws.transcribe.Transcribe.StartStreamTranscription",
                 "x-amzn-transcribe-language-code": language_code(language), "x-amzn-transcribe-media-encoding": "pcm",
                 "x-amzn-transcribe-sample-rate": str(audio.sample_rate)}
        if diarize:
            extra["x-amzn-transcribe-show-speaker-label"] = "true"
        step = int(audio.sample_rate * 0.1) * 2  # 100 ms of audio per event
        headers, body = aws_stream_request(
            url=url, region=region, access_key=cred[0], secret_key=cred[1], session_token=cred[2] if len(cred) == 3 else None, headers=extra,
            chunks=[audio.pcm[i:i + step] for i in range(0, len(audio.pcm), step)], algorithm=str(self.cfg.extra.get("event_algorithm") or EVENT_ALGORITHM))
        r = await self.send("POST", url, content=body, headers={k: v for k, v in headers.items() if k != "host"})
        try:
            events = es_decode(r.content)
        except ValueError as e:
            raise SpeechError("bad_output", str(e), engine=self.cfg.name) from e
        finals, interim, segs = [], [], []
        for hdr, payload in events:
            if hdr.get(":message-type") == "exception":
                name = str(hdr.get(":exception-type") or hdr.get(":event-type") or "")
                kind = {"BadRequestException": "bad_request", "LimitExceededException": "rate_limit",
                        "UnrecognizedClientException": "auth"}.get(name, "unavailable")
                raise SpeechError(kind, name, engine=self.cfg.name)
            if hdr.get(":event-type") != "TranscriptEvent":
                continue
            try:
                results = json.loads(payload)["Transcript"]["Results"]
            except (ValueError, KeyError, TypeError) as e:
                raise SpeechError("bad_output", "unreadable transcript event", engine=self.cfg.name) from e
            for res in results:
                alt = (res.get("Alternatives") or [{}])[0]
                text = str(alt.get("Transcript") or "").strip()
                if res.get("IsPartial"):
                    interim.append(text)
                    continue
                finals.append(text)
                segs += [Segment(str(i.get("Content", "")), _secs(i.get("StartTime")), _secs(i.get("EndTime")),
                                 speaker=None if i.get("Speaker") is None else str(i.get("Speaker")), confidence=i.get("Confidence"))
                         for i in alt.get("Items") or [] if i.get("Type", "pronunciation") == "pronunciation"]
        return self.result(" ".join(finals), language, segments=segs, interim=[t for t in interim if t])


class CustomSpeech(SpeechAdapter):
    """Any HTTP speech service, described by a small mapping in ``extra``:

    ``request``: "binary" (audio as the body, default) or "json_base64"; ``audio_field`` / ``language_field`` (JSON field or
    query parameter names); ``content_type``; ``auth_header`` and ``auth_prefix``; ``text_path`` and ``segments_path``
    (dot paths into the JSON response); ``segment_fields`` (names of text/start/end/speaker inside a segment, in seconds).
    """

    kind, label = "custom", "Custom HTTP speech service"
    capabilities = SpeechCapabilities(word_times=True)
    needs_credential = False
    notes = "Describe the request and response with extra.* (see the adapter documentation)."

    async def transcribe(self, audio: Audio, *, language: str = "en", hints: list[str] | None = None,
                         diarize: bool = False) -> Transcript:
        x = self.cfg.extra
        headers: dict[str, str] = {}
        if self.cfg.credential:
            headers[str(x.get("auth_header") or "authorization")] = f"{x.get('auth_prefix', 'Bearer ')}{self.cfg.credential}"
        lang_field = str(x.get("language_field") or "language")
        if x.get("request") == "json_base64":
            r = await self.send("POST", self.base, headers=headers, json={
                str(x.get("audio_field") or "audio"): base64.b64encode(audio.wav()).decode(), lang_field: language_code(language),
                "sample_rate": audio.sample_rate})
        else:
            r = await self.send("POST", self.base, params={lang_field: language_code(language)}, content=audio.wav(),
                                headers={**headers, "content-type": str(x.get("content_type") or "audio/wav")})
        d = self.parse(r)
        f = {"text": "text", "start": "start", "end": "end", "speaker": "speaker", **(x.get("segment_fields") or {})}
        raw = _dig(d, str(x.get("segments_path") or "segments"))
        segs = [Segment(str(s.get(f["text"], "")).strip(), _secs(s.get(f["start"])), _secs(s.get(f["end"])),
                        speaker=None if s.get(f["speaker"]) is None else str(s.get(f["speaker"])))
                for s in (raw if isinstance(raw, list) else []) if isinstance(s, dict)]
        text = _dig(d, str(x.get("text_path") or "text"))
        if not isinstance(text, str):
            raise SpeechError("bad_output", "the response has no text at the configured path", engine=self.cfg.name)
        return self.result(text, language, segments=segs)


def _dig(data: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        elif isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return None
    return data


SPEECH_ADAPTERS: dict[str, type[SpeechAdapter]] = {
    a.kind: a for a in (WhisperApi, FasterWhisperLocal, AzureSpeech, GoogleSpeech, AwsTranscribe, Deepgram, CustomSpeech, SandboxSpeech)}


def build(cfg: SpeechConfig, client: httpx.AsyncClient) -> SpeechAdapter:
    cls = SPEECH_ADAPTERS.get(cfg.kind)
    if cls is None:
        raise SpeechError("unsupported", f"unknown speech engine kind '{cfg.kind}'", engine=cfg.name)
    return cls(cfg, client)


def speech_catalog() -> list[dict[str, Any]]:
    """What each adapter declares. ``live_verified`` is False for all of them: none has been run against the
    real service from this repository."""
    return [{"kind": a.kind, "label": a.label, "docs": a.docs, "default_endpoint": a.default_endpoint,
             "needs_credential": a.needs_credential, "capabilities": asdict(a.capabilities), "notes": a.notes,
             "evidence": "sandbox" if a.kind == "sandbox" else "mock", "live_verified": False} for a in SPEECH_ADAPTERS.values()]


async def timed(adapter: SpeechAdapter, audio: Audio, **kw: Any) -> Transcript:
    t0 = time.perf_counter()
    out = await adapter.transcribe(audio, **kw)
    out.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return out
