"""Unit tests for Deepgram (nova-3 + aura-2) and Cartesia (sonic-3) providers."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, main
from app.asr import service as asr_service
from app.tts import service as tts_service


class ProviderRegistryAndTests(unittest.TestCase):
    def test_key_registry_and_voices_endpoint(self) -> None:
        self.assertEqual(config.KEY_REGISTRY.get("deepgram"), "DEEPGRAM_API_KEY")
        self.assertEqual(config.KEY_REGISTRY.get("cartesia"), "CARTESIA_API_KEY")
        self.assertEqual(main._KEY_HEADERS.get("x-deepgram-key"), "deepgram")
        self.assertEqual(main._KEY_HEADERS.get("x-cartesia-key"), "cartesia")

        client = TestClient(main.app)
        resp = client.get("/voices")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("deepgram", body["asr"])
        self.assertIn("deepgram", body["tts"])
        self.assertIn("cartesia", body["tts"])
        self.assertIn("aura-2-asteria-en", body["tts"]["deepgram"])
        self.assertIn("Tessa (Cartesia)", body["tts"]["cartesia"])

    def test_deepgram_asr_auto_and_pinned_lang(self) -> None:
        calls: list[dict] = []

        class FakeResp:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {
                    "results": {
                        "channels": [
                            {
                                "detected_language": "hi",
                                "alternatives": [{"transcript": "नमस्ते जस्टडायल"}],
                            }
                        ]
                    }
                }

        def fake_post(url: str, **kwargs):
            calls.append({"url": url, **kwargs})
            return FakeResp()

        import io
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 1600)
        wav_bytes = buf.getvalue()

        with patch.object(asr_service._CLIENT, "post", side_effect=fake_post):
            out_auto = asr_service.transcribe(
                wav_bytes,
                provider="deepgram",
                api_key="dg-test-key",
                language="auto",
            )
            out_hi = asr_service.transcribe(
                wav_bytes,
                provider="deepgram",
                api_key="dg-test-key",
                language="hi",
            )

        self.assertEqual(out_auto["text"], "नमस्ते जस्टडायल")
        self.assertEqual(out_auto["provider"], "deepgram")
        self.assertEqual(out_auto["language"], "auto")
        self.assertEqual(calls[0]["params"]["model"], "nova-3")
        self.assertEqual(calls[0]["params"]["language"], "multi")
        self.assertNotIn("detect_language", calls[0]["params"])
        self.assertEqual(calls[0]["headers"]["Authorization"], "Token dg-test-key")

        self.assertEqual(out_hi["text"], "नमस्ते जस्टडायल")
        self.assertEqual(out_hi["language"], "hi")
        self.assertEqual(calls[1]["params"]["language"], "hi")
        self.assertNotIn("detect_language", calls[1]["params"])

    def test_deepgram_tts_calls_aura2_and_normalizes(self) -> None:
        calls: list[dict] = []

        class FakeResp:
            status_code = 200
            content = b"ID3-deepgram-mp3"

        def fake_post(url: str, **kwargs):
            calls.append({"url": url, **kwargs})
            return FakeResp()

        with patch.object(tts_service._CLIENT, "post", side_effect=fake_post):
            out = tts_service.synthesize(
                "3 kW plan costs ₹58,000",
                provider="deepgram",
                voice="aura-2-thalia-en",
                api_key="dg-test-key",
                language="en",
            )

        self.assertEqual(out["audio"], b"ID3-deepgram-mp3")
        self.assertEqual(out["media_type"], "audio/mpeg")
        self.assertEqual(out["voice"], "aura-2-thalia-en")
        self.assertEqual(calls[0]["url"], "https://api.deepgram.com/v1/speak")
        self.assertEqual(calls[0]["params"], {"model": "aura-2-thalia-en", "encoding": "mp3"})
        self.assertEqual(calls[0]["headers"]["Authorization"], "Token dg-test-key")
        self.assertIn("kilowatt", calls[0]["json"]["text"])

    def test_cartesia_tts_calls_sonic3_and_sets_language(self) -> None:
        calls: list[dict] = []

        class FakeResp:
            status_code = 200
            content = b"ID3-cartesia-mp3"

        def fake_post(url: str, **kwargs):
            calls.append({"url": url, **kwargs})
            return FakeResp()

        with patch.object(tts_service._CLIENT, "post", side_effect=fake_post):
            out_hi = tts_service.synthesize(
                "दाम ₹58,000 है।",
                provider="cartesia",
                voice="Tessa (Cartesia)",
                api_key="car-test-key",
            )
            out_en = tts_service.synthesize(
                "JD Verified plan costs ₹12,000.",
                provider="cartesia",
                voice="Studio Woman (Cartesia)",
                api_key="car-test-key",
                language="en",
            )

        self.assertEqual(out_hi["audio"], b"ID3-cartesia-mp3")
        self.assertEqual(calls[0]["url"], "https://api.cartesia.ai/tts/bytes")
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer car-test-key")
        self.assertEqual(calls[0]["json"]["model_id"], "sonic-3")
        self.assertEqual(
            calls[0]["json"]["voice"],
            {"mode": "id", "id": "6ccbfb76-1fc6-48f7-b71d-91ac6298247b"},
        )
        self.assertEqual(calls[0]["json"]["language"], "hi")
        self.assertIn("रुपये", calls[0]["json"]["transcript"])

        self.assertEqual(out_en["audio"], b"ID3-cartesia-mp3")
        self.assertEqual(calls[1]["json"]["language"], "en")
        self.assertEqual(
            calls[1]["json"]["voice"],
            {"mode": "id", "id": "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"},
        )

    def test_tts_pcm_24000_across_providers_and_wav_strip(self) -> None:
        calls: list[dict] = []

        class FakeResp:
            status_code = 200

            def __init__(self, content: bytes = b"\x01\x02\x03\x04") -> None:
                self.content = content

            @staticmethod
            def json() -> dict:
                return {"candidates": [{"content": {"parts": [{"inlineData": {"data": "AQI="}}]}}]}

        def fake_post(url: str, **kwargs):
            calls.append({"url": url, **kwargs})
            if "deepgram" in url:
                # Minimal RIFF/WAVE wrapper + 4 bytes PCM to verify WAV header stripping
                return FakeResp(b"RIFF\x28\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\xc0]\x00\x00\x80\xbb\x00\x00\x02\x00\x10\x00data\x04\x00\x00\x00\x05\x06\x07\x08")
            return FakeResp()

        with patch.object(tts_service._CLIENT, "post", side_effect=fake_post):
            el = tts_service.synthesize("Hello JD", provider="elevenlabs", api_key="k", output_format="pcm_24000")
            dg = tts_service.synthesize("Hello JD", provider="deepgram", api_key="k", output_format="pcm_24000")
            ca = tts_service.synthesize("Hello JD", provider="cartesia", api_key="k", output_format="pcm_24000")
            oa = tts_service.synthesize("Hello JD", provider="openai", api_key="k", output_format="pcm_24000")
            gm = tts_service.synthesize("Hello JD", provider="gemini", api_key="k", output_format="pcm_24000")

        self.assertEqual(el["media_type"], "audio/pcm;rate=24000")
        self.assertEqual(calls[0]["params"], {"output_format": "pcm_24000"})
        self.assertEqual(dg["audio"], b"\x05\x06\x07\x08")
        self.assertEqual(calls[1]["params"]["encoding"], "linear16")
        self.assertEqual(calls[2]["json"]["output_format"], {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 24000})
        self.assertEqual(calls[3]["json"]["response_format"], "pcm")
        self.assertEqual(gm["audio"], b"\x01\x02")
        self.assertEqual(tts_service._default_voice("elevenlabs", None), "Monika (Indian)")

    def test_is_pcm16_wav_and_transcribe_skips_ffmpeg(self) -> None:
        from app import audio

        wav_16k = audio.pcm_to_wav(b"\x00\x00" * 1600, sample_rate=16000, channels=1, bits=16)
        wav_24k = audio.pcm_to_wav(b"\x00\x00" * 1600, sample_rate=24000, channels=1, bits=16)
        self.assertTrue(audio.is_pcm16_wav(wav_16k))
        self.assertFalse(audio.is_pcm16_wav(wav_24k))
        self.assertFalse(audio.is_pcm16_wav(b"not-a-wav"))

        class FakeResp:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {"results": {"channels": [{"alternatives": [{"transcript": "नमस्ते"}]}]}}

        with patch.object(asr_service.audio, "to_wav", side_effect=AssertionError("should skip ffmpeg")), \
             patch.object(asr_service._CLIENT, "post", return_value=FakeResp()):
            out = asr_service.transcribe(wav_16k, provider="deepgram", api_key="dg-key", language="auto")
        self.assertEqual(out["text"], "नमस्ते")


if __name__ == "__main__":
    unittest.main()
