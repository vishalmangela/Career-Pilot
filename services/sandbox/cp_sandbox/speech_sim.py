"""Simulated speech-to-text services, one per wire format the speech adapters speak.

None of them recognises speech. A test registers an audio fixture (the SHA-256 of its PCM samples and the text
that was spoken in it); a request carrying that audio gets that text back in the provider's response shape.
Unknown audio gets an empty result. Every route checks the credential the way the real service would, so a
contract test fails when an adapter sends it in the wrong place.

  POST /_control/stt/fixtures                                         register {audio_sha256, transcript, speakers?}
  POST /stt/{slot}/whisper/v1/audio/transcriptions                    OpenAI-style multipart
  POST /stt/{slot}/azure/stt/speech/recognition/conversation/cognitiveservices/v1
  POST /stt/{slot}/google/v1/speech:recognize
  POST /stt/{slot}/deepgram/v1/listen
  POST /stt/{slot}/aws/stream-transcription                           event-stream body with a signature chain
  POST /stt/{slot}/custom                                             plain JSON {text, segments}
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from cp_gateway import speech as sp
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .timing import hold

router = APIRouter()
KEY = os.environ.get("CP_SANDBOX_STT_KEY", "sandbox-only-credential-0000")
AWS_ACCESS_KEY = "AKIASANDBOX000000000"

fixtures: dict[str, dict[str, Any]] = {}
requests: list[dict[str, Any]] = []
slot_of: Callable[[str], Any] | None = None  # set by the app: returns the fault/behaviour slot for a name


def same(got: str | None, want: str) -> bool:
    return hmac.compare_digest((got or "").encode(), want.encode())


def reset() -> None:
    fixtures.clear()
    requests.clear()


class Fixture(BaseModel):
    audio_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    transcript: str = Field(max_length=20000)
    speakers: list[str] | None = None  # optional speaker label per word


@router.post("/_control/stt/fixtures")
async def add_fixture(body: Fixture) -> dict[str, Any]:
    fixtures[body.audio_sha256] = body.model_dump()
    return {"fixtures": len(fixtures)}


async def _gate(slot: str, kind: str, audio: sp.Audio | None, *, authorised: bool, language: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Record the request, apply the slot's faults and delay, and return the fixture (or an empty one)."""
    st = slot_of(f"stt-{slot}") if slot_of else None
    fault = st.take_fault() if st else None
    requests.append({"slot": slot, "kind": kind, "audio_sha256": audio.sha256 if audio else None,
                     "duration_ms": audio.duration_ms if audio else 0, "sample_rate": audio.sample_rate if audio else None,
                     "language": language, "authorised": authorised, "at": datetime.now(UTC).isoformat(), **(extra or {})})
    del requests[:-500]
    if st and st.control.delay_ms:
        await hold(st.control.delay_ms / 1000)
    if fault == "timeout":
        await asyncio.sleep(st.control.timeout_hold_s)
        raise HTTPException(504, "simulated timeout")
    if fault in ("outage", "mid_stream"):
        raise HTTPException(503, "simulated outage")
    if fault == "rate_limit":
        raise HTTPException(429, "simulated rate limit", headers={"retry-after": "1"})
    if fault == "auth" or not authorised:
        raise HTTPException(401, "credential rejected")
    if audio is None:
        raise HTTPException(400, "no readable audio")
    fx = fixtures.get(audio.sha256) or {"transcript": "", "speakers": None}
    return {"text": fx["transcript"], "words": words(fx, audio.duration_ms), "duration_ms": audio.duration_ms}


def words(fx: dict[str, Any], duration_ms: int) -> list[dict[str, Any]]:
    ws = str(fx.get("transcript") or "").split()
    per = duration_ms / len(ws) if ws else 0
    spk = fx.get("speakers") or []
    return [{"word": w, "start": round(i * per / 1000, 3), "end": round((i + 1) * per / 1000, 3),
             "speaker": spk[i] if i < len(spk) else None} for i, w in enumerate(ws)]


def _wav(data: bytes) -> sp.Audio | None:
    try:
        return sp.Audio.from_wav(data)
    except sp.SpeechError:
        return None


@router.post("/stt/{slot}/whisper/v1/audio/transcriptions")
async def whisper(slot: str, request: Request) -> dict[str, Any]:
    form = await request.form()
    upload = form.get("file")
    audio = _wav(await upload.read()) if upload is not None and hasattr(upload, "read") else None
    ok = same(request.headers.get("authorization"), f"Bearer {KEY}")
    res = await _gate(slot, "whisper", audio, authorised=ok, language=str(form.get("language") or ""),
                      extra={"model": form.get("model"), "prompt": form.get("prompt"), "response_format": form.get("response_format")})
    out: dict[str, Any] = {"text": res["text"]}
    if form.get("response_format") == "verbose_json":
        out.update(language=str(form.get("language") or ""), duration=res["duration_ms"] / 1000,
                   segments=[{"id": 0, "start": 0.0, "end": res["duration_ms"] / 1000, "text": res["text"]}] if res["text"] else [])
    return out


@router.post("/stt/{slot}/azure/stt/speech/recognition/conversation/cognitiveservices/v1")
async def azure(slot: str, request: Request) -> dict[str, Any]:
    lang = request.query_params.get("language")
    if not lang:
        raise HTTPException(400, "the language parameter is required")
    ctype = request.headers.get("content-type", "")
    audio = _wav(await request.body()) if ctype.startswith("audio/wav") and "samplerate=16000" in ctype else None
    res = await _gate(slot, "azure_speech", audio, authorised=same(request.headers.get("ocp-apim-subscription-key"), KEY), language=lang,
                      extra={"format": request.query_params.get("format"), "content_type": ctype})
    if audio is not None and audio.sample_rate != 16000:
        raise HTTPException(400, "audio must be 16 kHz")
    if not res["text"]:
        return {"RecognitionStatus": "NoMatch", "Offset": 0, "Duration": 0}
    return {"RecognitionStatus": "Success", "Offset": 0, "Duration": res["duration_ms"] * 10_000, "DisplayText": res["text"],
            "NBest": [{"Confidence": 0.91, "Display": res["text"], "Lexical": res["text"].lower(), "ITN": res["text"].lower(),
                       "MaskedITN": res["text"].lower()}]}


@router.post("/stt/{slot}/google/v1/speech:recognize")
async def google(slot: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    cfg = body.get("config") or {}
    audio = None
    if cfg.get("encoding") == "LINEAR16" and isinstance(cfg.get("sampleRateHertz"), int):
        try:
            audio = sp.Audio(base64.b64decode((body.get("audio") or {}).get("content") or "", validate=True), cfg["sampleRateHertz"])
        except ValueError:
            audio = None
    ok = same(request.headers.get("authorization"), f"Bearer {KEY}") or same(request.headers.get("x-goog-api-key"), KEY)
    res = await _gate(slot, "google_speech", audio, authorised=ok, language=str(cfg.get("languageCode") or ""),
                      extra={"config": {k: v for k, v in cfg.items() if k != "speechContexts"},
                             "phrases": [p for c in cfg.get("speechContexts") or [] for p in c.get("phrases") or []]})
    if not cfg.get("languageCode"):
        raise HTTPException(400, "languageCode is required")
    if not res["text"]:
        return {"results": [], "totalBilledTime": "0s"}
    diar = bool((cfg.get("diarizationConfig") or {}).get("enableSpeakerDiarization"))
    ws = [{"word": w["word"], "startTime": f"{w['start']:.3f}s", "endTime": f"{w['end']:.3f}s",
           **({"speakerLabel": w["speaker"]} if diar and w["speaker"] else {})} for w in res["words"]]
    return {"results": [{"alternatives": [{"transcript": res["text"], "confidence": 0.9, "words": ws}], "languageCode": cfg["languageCode"]}],
            "totalBilledTime": f"{res['duration_ms'] / 1000:.0f}s", "requestId": "sim"}


@router.post("/stt/{slot}/deepgram/v1/listen")
async def deepgram(slot: str, request: Request) -> dict[str, Any]:
    q = request.query_params
    audio = _wav(await request.body()) if request.headers.get("content-type", "").startswith("audio/") else None
    res = await _gate(slot, "deepgram", audio, authorised=same(request.headers.get("authorization"), f"Token {KEY}"), language=q.get("language") or "",
                      extra={"model": q.get("model"), "keyterm": q.getlist("keyterm"), "diarize_model": q.get("diarize_model")})
    diar = bool(q.get("diarize_model"))
    ws = [{"word": w["word"].lower(), "punctuated_word": w["word"], "start": w["start"], "end": w["end"], "confidence": 0.95,
           **({"speaker": int(w["speaker"])} if diar and str(w["speaker"] or "").isdigit() else {})} for w in res["words"]]
    return {"metadata": {"duration": res["duration_ms"] / 1000, "channels": 1},
            "results": {"channels": [{"alternatives": [{"transcript": res["text"], "confidence": 0.95 if res["text"] else 0.0, "words": ws}]}]}}


def _aws_exception(name: str, message: str) -> Response:
    hdr = sp.es_header(":content-type", "application/json") + sp.es_header(":exception-type", name) + sp.es_header(":message-type", "exception")
    return Response(content=sp.es_message(hdr, json.dumps({"Message": message}).encode()), media_type="application/vnd.amazon.eventstream")


@router.post("/stt/{slot}/aws/stream-transcription")
async def aws(slot: str, request: Request) -> Response:
    h = request.headers
    raw = await request.body()
    auth = h.get("authorization", "")
    try:
        cred = auth.split("Credential=")[1].split(",")[0]
        seed = auth.split("Signature=")[1].strip()
        access, date, region, service, _ = cred.split("/")
        frames = sp.es_decode(raw)
    except (IndexError, ValueError):
        return _aws_exception("BadRequestException", "unreadable request")
    ok = same(access, AWS_ACCESS_KEY) and service == "transcribe" and h.get("x-amz-content-sha256") == "STREAMING-AWS4-HMAC-SHA256-EVENTS"
    key = sp._aws_key(KEY, date, region, service)  # noqa: SLF001 - the simulator shares the signing primitive
    prior, pcm, ended = seed, b"", False
    for hdr, payload in frames:
        if ended:  # nothing may follow the end frame
            ok = False
        date_header = sp.es_header(":date", datetime.fromtimestamp(int(hdr.get(":date", 0)) / 1000, UTC))
        to_sign = "\n".join([sp.EVENT_ALGORITHM, h.get("x-amz-date", ""), f"{date}/{region}/{service}/aws4_request", prior,
                             hashlib.sha256(date_header).hexdigest(), hashlib.sha256(payload).hexdigest()])
        want = hmac.new(key, to_sign.encode(), hashlib.sha256).digest()
        got = hdr.get(":chunk-signature", b"")
        if not isinstance(got, bytes) or not hmac.compare_digest(want, got):
            ok = False
            break
        prior = want.hex()
        if not payload:
            ended = True
            continue
        try:
            ((inner, chunk),) = sp.es_decode(payload)
        except ValueError:
            return _aws_exception("BadRequestException", "unreadable audio event")
        if inner.get(":event-type") != "AudioEvent" or inner.get(":message-type") != "event":
            return _aws_exception("BadRequestException", "unexpected event")
        pcm += chunk
    rate = int(h.get("x-amzn-transcribe-sample-rate") or 0)
    audio = sp.Audio(pcm, rate) if pcm and rate and h.get("x-amzn-transcribe-media-encoding") == "pcm" and ended else None
    try:
        res = await _gate(slot, "aws_transcribe", audio, authorised=ok, language=h.get("x-amzn-transcribe-language-code") or "",
                          extra={"events": len(frames), "target": h.get("x-amz-target"), "http_version": request.scope.get("http_version")})
    except HTTPException as e:
        if e.status_code == 401:
            return _aws_exception("UnrecognizedClientException", "the request signature is not valid")
        if e.status_code == 400:
            return _aws_exception("BadRequestException", "no audio")
        raise

    def event(text: str, partial: bool, items: list[dict[str, Any]]) -> bytes:
        hdr = sp.es_header(":content-type", "application/json") + sp.es_header(":event-type", "TranscriptEvent") + sp.es_header(":message-type", "event")
        result = {"Alternatives": [{"Transcript": text, "Items": items}], "IsPartial": partial, "StartTime": 0.0,
                  "EndTime": res["duration_ms"] / 1000, "ResultId": "sim"}
        return sp.es_message(hdr, json.dumps({"Transcript": {"Results": [result] if text else []}}).encode())

    ws = res["words"]
    items = [{"Content": w["word"], "StartTime": w["start"], "EndTime": w["end"], "Type": "pronunciation",
              **({"Speaker": w["speaker"]} if w["speaker"] else {})} for w in ws]
    half = " ".join(w["word"] for w in ws[: max(1, len(ws) // 2)]) if ws else ""
    body = (event(half, True, []) if half else b"") + event(res["text"], False, items)
    return Response(content=body, media_type="application/vnd.amazon.eventstream", headers={"x-amzn-transcribe-session-id": "sim"})


@router.post("/stt/{slot}/custom")
async def custom(slot: str, request: Request) -> dict[str, Any]:
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("application/json"):
        body = await request.json()
        try:
            audio = _wav(base64.b64decode(body.get("clip") or body.get("audio") or "", validate=True))
        except ValueError:
            audio = None
        lang = str(body.get("lang") or body.get("language") or "")
    else:
        audio, lang = _wav(await request.body()), request.query_params.get("lang") or request.query_params.get("language") or ""
    ok = same(request.headers.get("x-api-key"), KEY) or same(request.headers.get("authorization"), f"Bearer {KEY}")
    res = await _gate(slot, "custom", audio, authorised=ok, language=lang, extra={"content_type": ctype})
    return {"output": {"transcript": res["text"], "parts": [{"t": w["word"], "from": w["start"], "to": w["end"], "who": w["speaker"]} for w in res["words"]]},
            "text": res["text"], "segments": [{"text": w["word"], "start": w["start"], "end": w["end"]} for w in res["words"]]}
