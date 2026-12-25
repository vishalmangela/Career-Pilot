"""Speech adapter contract, run for every engine kind against the sandbox's wire-format simulators.

Evidence label ``sandbox``: each adapter sends a real HTTP request to a simulator that checks the credential and
request shape the way the vendor documents them, and answers in the vendor's response shape. The simulators do
not recognise speech (they return the text registered for the clip), and nothing here shows that a vendor's
real service accepts the request.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest
from cp_gateway import speech as sp
from cp_gateway.egress import EgressPolicy, guarded_client

from tests.helpers import CUSTOM_STT, SANDBOX_AWS_ACCESS_KEY, SANDBOX_CREDENTIAL, spoken

pytestmark = pytest.mark.evidence("sandbox")

TEXT = "How do you design Azure high availability and what is your RPO?"
HTTP_KINDS = ["sandbox", "whisper", "azure_speech", "google_speech", "deepgram", "aws_transcribe", "custom"]


def origin(sandbox: Any) -> str:
    u = urlsplit(sandbox.base)
    return f"{u.hostname}:{u.port}"


def client(sandbox: Any, **policy: Any) -> Any:
    return guarded_client(EgressPolicy(allow_private=True, only_origins={origin(sandbox)}, purpose="stt:contract", **policy), timeout=6)


def config(sandbox: Any, kind: str, slot: str, *, credential: str | None = SANDBOX_CREDENTIAL, **over: Any) -> sp.SpeechConfig:
    if kind == "aws_transcribe" and credential:
        credential = f"{SANDBOX_AWS_ACCESS_KEY}:{credential}"
    return sp.SpeechConfig(name=f"{kind}-{slot}", kind=kind, endpoint=sandbox.stt_url(slot, kind), region="ap-south-1",
                           credential=None if kind == "sandbox" else credential, timeout_s=over.pop("timeout_s", 4),
                           extra=CUSTOM_STT if kind == "custom" else {}, **over)


@pytest.mark.parametrize("kind", HTTP_KINDS)
async def test_speech_adapter_contract(kind: str, sandbox: Any, evidence_note: Any) -> None:
    slot = f"c-{kind.replace('_', '-')}"
    clip = spoken(TEXT)
    words = TEXT.split()
    await sandbox.speech(clip, TEXT, speakers=["1"] * 6 + ["2"] * (len(words) - 6))
    caps = sp.SPEECH_ADAPTERS[kind].capabilities
    async with client(sandbox) as http:
        adapter = sp.build(config(sandbox, kind, slot), http)

        # ---- the registered text comes back through the vendor's response shape
        tr = await sp.timed(adapter, clip, language="en-IN", hints=["Azure", "RPO"], diarize=True)
        assert tr.text == TEXT and tr.latency_ms > 0 and tr.language == "en-IN"
        if caps.word_times and kind != "azure_speech":
            assert tr.segments and tr.segments[-1].end_ms <= clip.duration_ms + 5
        if caps.diarization:
            assert {s.speaker for s in tr.segments if s.speaker} == {"1", "2"}
        if caps.interim:
            assert tr.interim and all(TEXT.startswith(i) for i in tr.interim)
        seen = (await sandbox.stt_requests(slot))[-1]
        assert seen["audio_sha256"] == clip.sha256 and seen["duration_ms"] == clip.duration_ms
        if kind != "sandbox":
            assert seen["authorised"] is True and seen["kind"] == kind and seen["sample_rate"] == 16000
        assert seen["language"] in ("en-IN", "en")  # each engine gets the code it documents
        if kind == "whisper":
            assert seen["language"] == "en" and "Azure" in seen["prompt"] and seen["model"] == "whisper-1"
        if kind == "google_speech":
            assert seen["phrases"] == ["Azure", "RPO"] and seen["config"]["diarizationConfig"] == {"enableSpeakerDiarization": True}
        if kind == "deepgram":
            assert seen["keyterm"] == ["Azure", "RPO"] and seen["model"] == "nova-3" and seen["diarize_model"]
        if kind == "aws_transcribe":
            assert seen["events"] >= 2 and seen["target"] == "com.amazonaws.transcribe.Transcribe.StartStreamTranscription"

        # ---- Hindi, Marathi and Hinglish map to the engine's own codes
        for lang, expect in [("hi", ("hi-IN", "hi")), ("mr", ("mr-IN", "mr")), ("hinglish", ("hi-IN", "hi"))]:
            await adapter.transcribe(clip, language=lang)
            got = (await sandbox.stt_requests(slot))[-1]
            assert got["language"] in expect, (lang, got["language"])
            if kind == "google_speech" and lang == "hinglish":
                assert got["config"]["alternativeLanguageCodes"] == ["en-IN"]

        # ---- audio the simulator has no text for gives an empty transcript, not an invented one
        assert (await adapter.transcribe(spoken("something nobody registered"), language="en-IN")).text == ""

        # ---- failures are normalised
        for fault, kind_of_error in [("outage", "unavailable"), ("rate_limit", "rate_limit"), ("auth", "auth")]:
            await sandbox.stt(slot, fault=fault, fault_count=1)
            with pytest.raises(sp.SpeechError) as e:
                await adapter.transcribe(clip, language="en-IN")
            assert e.value.kind == kind_of_error, (fault, e.value.kind, e.value.detail)
        assert (await adapter.transcribe(clip, language="en-IN")).text == TEXT  # and the engine recovers

        await sandbox.stt(slot, fault="timeout", fault_count=1, timeout_hold_s=3)
        slow = sp.build(config(sandbox, kind, slot, timeout_s=1), http)
        with pytest.raises(sp.SpeechError) as e:
            await slow.transcribe(clip, language="en-IN")
        assert e.value.kind == "timeout"
        await sandbox.stt(slot)

        # ---- a wrong credential is refused where the vendor expects it
        if kind != "sandbox":
            with pytest.raises(sp.SpeechError) as e:
                await sp.build(config(sandbox, kind, slot, credential="wrong-value"), http).transcribe(clip, language="en-IN")
            assert e.value.kind == "auth"
            assert (await sandbox.stt_requests(slot))[-1]["authorised"] is False
            with pytest.raises(sp.SpeechError) as e:
                await sp.build(config(sandbox, kind, slot, credential=None), http).transcribe(clip, language="en-IN")
            assert e.value.kind == "auth"  # refused before any request is made

    # ---- the client is bound to the engine's own origin: any other destination is blocked before a connection
    before = len(await sandbox.stt_requests(slot))
    async with guarded_client(EgressPolicy(allow_private=True, only_origins={"stt.example.invalid:443"}, purpose="stt:contract"), timeout=3) as bound:
        with pytest.raises(sp.SpeechError) as e:
            await sp.build(config(sandbox, kind, slot), bound).transcribe(clip, language="en-IN")
        assert e.value.kind == "blocked"
    assert len(await sandbox.stt_requests(slot)) == before
    evidence_note(kind=kind, recognition="simulated: the simulator returns the text registered for the clip",
                  checks=["transcript", "language codes", "hints", "error normalisation", "credential placement", "origin binding"])


async def test_local_only_mode_blocks_a_hosted_engine_at_the_network_boundary() -> None:
    """With local-only on, a client refuses a public address even if a caller builds an adapter for it."""
    clip = spoken(TEXT)
    for kind, endpoint in [("whisper", None), ("deepgram", None), ("google_speech", None), ("azure_speech", "https://centralindia.stt.speech.microsoft.com")]:
        cfg = sp.SpeechConfig(name=kind, kind=kind, endpoint=endpoint, credential=SANDBOX_CREDENTIAL, timeout_s=3)
        async with guarded_client(EgressPolicy(local_only=True, purpose="stt:contract"), timeout=3) as http:
            with pytest.raises(sp.SpeechError) as e:
                await sp.build(cfg, http).transcribe(clip, language="en-IN")
            assert e.value.kind == "blocked", (kind, e.value.kind, e.value.detail)


async def test_in_process_whisper_reports_honestly_when_it_is_not_installed() -> None:
    adapter = sp.build(sp.SpeechConfig(name="fw", kind="faster_whisper", privacy="local", model="small"), None)  # type: ignore[arg-type]
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        with pytest.raises(sp.SpeechError) as e:
            await adapter.transcribe(spoken(TEXT), language="en-IN")
        assert e.value.kind == "not_installed"
        pytest.skip("faster-whisper is not installed on this host: in-process recognition was not exercised")
    pytest.skip("faster-whisper is installed, but running it needs a model download that tests do not perform")
