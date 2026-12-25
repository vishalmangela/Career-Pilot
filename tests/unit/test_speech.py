"""Audio handling, voice-activity detection, language codes and the AWS event-stream codec (no network)."""

from __future__ import annotations

import io
import struct
import wave

import pytest
from cp_api.domain.interview import utterance_boundary
from cp_gateway import speech as sp

from tests.helpers import spoken

pytestmark = pytest.mark.evidence("local")


def wav_bytes(samples: list[int], rate: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples) if width == 2 else bytes(s & 0xFF for s in samples))
    return buf.getvalue()


def test_wav_is_validated_and_normalised() -> None:
    clip = sp.Audio.from_wav(wav_bytes([1000, -1000] * 8000))
    assert clip.sample_rate == 16000 and clip.duration_ms == 1000 and len(clip.sha256) == 64
    assert sp.Audio.from_wav(clip.wav()).sha256 == clip.sha256  # round trip keeps the samples

    stereo = sp.Audio.from_wav(wav_bytes([1000, 3000] * 16000, channels=2))
    assert stereo.duration_ms == 1000 and struct.unpack("<h", stereo.pcm[:2])[0] == 2000  # channels are averaged

    assert sp.Audio.from_wav(wav_bytes([0] * 44100, rate=44100)).at_rate(16000).sample_rate == 16000
    assert clip.slice_ms(250, 500).duration_ms == 250

    for bad, why in [(b"not audio at all", "not a readable WAV"), (wav_bytes([1] * 100, width=1), "16-bit"),
                     (wav_bytes([1] * 100, rate=4000), "8-48 kHz"), (wav_bytes([]), "empty"),
                     (wav_bytes([0] * (16000 * (sp.MAX_AUDIO_S + 1))), "at most"), (b"x" * (sp.MAX_AUDIO_BYTES + 1), "larger than")]:
        with pytest.raises(sp.SpeechError) as e:
            sp.Audio.from_wav(bad)
        assert e.value.kind == "bad_request" and why in e.value.detail, (why, e.value.detail)


def test_voice_activity_separates_speech_from_silence_and_noise() -> None:
    clip = spoken("how do you design high availability", lead_ms=400, tail_ms=900)
    vad = sp.voice_activity(clip)
    assert vad.speech and len(vad.segments) == 1
    start, end = vad.segments[0]
    assert 300 <= start <= 500 and clip.duration_ms - end >= 800  # the pause after the last word is measured
    trimmed = sp.trim_to_speech(clip, vad)
    assert trimmed.duration_ms < clip.duration_ms - 800 and sp.voice_activity(trimmed).speech

    assert sp.voice_activity(sp.Audio(bytes(32000))).speech is False  # digital silence
    hum = spoken("", lead_ms=1500, tail_ms=0, noise=90)  # steady low room noise only
    assert sp.voice_activity(hum).speech is False
    noisy = spoken("tell me about a major incident", noise=250)  # speech over a noisy room is still found
    nv = sp.voice_activity(noisy)
    assert nv.speech and nv.snr_db is not None and nv.snr_db > 10
    click = sp.Audio(bytes(16000) + struct.pack("<320h", *([9000] * 320)) + bytes(16000))  # a 20 ms click is not speech
    assert sp.voice_activity(click).speech is False


def test_language_codes_per_engine() -> None:
    assert sp.language_code("en-IN") == "en-IN" and sp.language_code("en") == "en-US" and sp.language_code("en-IN", "iso") == "en"
    assert sp.language_code("hi") == "hi-IN" and sp.language_code("mr") == "mr-IN" and sp.language_code("mr", "iso") == "mr"
    assert sp.language_code("hinglish") == "hi-IN" and sp.LANGUAGES["hinglish"]["alternatives"] == ["en-IN"]
    assert sp.language_code("ta-IN") == "ta-IN" and sp.language_code("ta-IN", "iso") == "ta"  # passed through for custom engines
    assert {"en", "en-IN", "hi", "mr", "hinglish"} <= set(sp.LANGUAGES)


def test_event_stream_codec_round_trips_and_rejects_corruption() -> None:
    headers = sp.es_header(":message-type", "event") + sp.es_header(":event-type", "AudioEvent") + sp.es_header(":chunk-signature", b"\x01\x02")
    frame = sp.es_message(headers, b"payload-bytes")
    assert sp.es_decode(frame + frame) == [({":message-type": "event", ":event-type": "AudioEvent", ":chunk-signature": b"\x01\x02"}, b"payload-bytes")] * 2
    broken = bytearray(frame)
    broken[-6] ^= 0xFF  # flip a payload bit: the message CRC no longer matches
    with pytest.raises(ValueError):
        sp.es_decode(bytes(broken))
    with pytest.raises(ValueError):
        sp.es_decode(frame[:-3])  # truncated


def test_catalog_lists_every_required_engine_and_claims_nothing_live() -> None:
    cat = {c["kind"]: c for c in sp.speech_catalog()}
    assert {"whisper", "faster_whisper", "azure_speech", "google_speech", "aws_transcribe", "deepgram", "custom", "sandbox"} <= set(cat)
    assert all(c["live_verified"] is False for c in cat.values())
    assert cat["faster_whisper"]["capabilities"]["local"] is True and cat["deepgram"]["capabilities"]["diarization"] is True


def test_the_pause_that_ends_an_utterance_adapts_to_what_was_said() -> None:
    q = utterance_boundary("How do you design Azure high availability?", 500)
    assert q["final"] is True and q["threshold_ms"] == 450
    hanging = utterance_boundary("How do you design Azure high availability and", 900)
    assert hanging["final"] is False and hanging["threshold_ms"] == 1500 and utterance_boundary(hanging_text := "so tell me about DR and", 1600)["final"]
    assert hanging_text
    statement = utterance_boundary("We run two regions in active passive", 600)
    assert statement["final"] is False and utterance_boundary("We run two regions in active passive", 850)["final"] is True
    assert utterance_boundary("", 400)["final"] is False
