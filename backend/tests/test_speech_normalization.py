"""Unit tests for TTS spoken-text normalization and Gemini ASR minimal thinking."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.asr import service as asr_service
from app.tts import service as tts_service


class SpeechNormalizationTests(unittest.TestCase):
    def test_hindi_se_range_and_per_kw(self) -> None:
        raw = "₹58,000 से ₹65,000 per kW तक हैं।"
        out = tts_service.normalize_for_speech(raw)
        self.assertEqual(out.count("रुपये"), 1)
        self.assertIn("प्रति किलोवाट", out)
        self.assertIn("अट्ठावन हज़ार से पैंसठ हज़ार रुपये प्रति किलोवाट", out)
        self.assertNotIn("₹", out)
        self.assertNotIn("kW", out)

    def test_hindi_prati_kw_sentence(self) -> None:
        raw = "सूर्याग्रिड का दाम ₹58,000 से ₹65,000 प्रति kW है।"
        out = tts_service.normalize_for_speech(raw)
        self.assertEqual(out.count("रुपये"), 1)
        self.assertEqual(
            out,
            "सूर्याग्रिड का दाम अट्ठावन हज़ार से पैंसठ हज़ार रुपये प्रति किलोवाट है।",
        )

    def test_bare_kw_and_dash_range_hindi(self) -> None:
        raw = "3 kW rooftop package ₹1,85,000 – ₹2,15,000"
        out = tts_service.normalize_for_speech(raw, language="hi")
        self.assertEqual(out.count("रुपये"), 1)
        self.assertIn("तीन किलोवाट", out)
        self.assertIn("एक लाख पचासी हज़ार से दो लाख पंद्रह हज़ार रुपये", out)
        self.assertNotIn("kW", out)

    def test_bare_kw_and_dash_range_english_and_hinglish(self) -> None:
        raw_en = "3 kW rooftop package ₹1,85,000 – ₹2,15,000"
        out_en = tts_service.normalize_for_speech(raw_en, language="en")
        self.assertEqual(out_en, "3 kilowatt rooftop package 1,85,000 to 2,15,000 rupees")

        raw_hi_latn = "3 kW rooftop package ₹1,85,000 – ₹2,15,000 ka hai"
        out_hi_latn = tts_service.normalize_for_speech(raw_hi_latn, language="auto")
        self.assertEqual(out_hi_latn, "3 kilowatt rooftop package 1,85,000 se 2,15,000 rupay ka hai")

    def test_to_range_and_km_variants(self) -> None:
        out_en = tts_service.normalize_for_speech("₹58,000 to ₹65,000 per km, 10 km", language="en")
        self.assertEqual(out_en.count("rupees"), 1)
        self.assertIn("per kilometer", out_en)
        self.assertIn("10 kilometer", out_en)

        out_hi = tts_service.normalize_for_speech("10 km दूरी, 3kW सिस्टम", language="hi")
        self.assertIn("दस किलोमीटर", out_hi)
        self.assertIn("तीन किलोवाट", out_hi)

    def test_gemini_asr_sets_minimal_thinking(self) -> None:
        captured: list[dict] = []

        class FakeResp:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {"candidates": [{"content": {"parts": [{"text": "नमस्ते"}]}}]}

        def fake_post(url: str, json: dict | None = None):
            captured.append(json or {})
            return FakeResp()

        with patch.object(asr_service._CLIENT, "post", side_effect=fake_post):
            txt = asr_service._gemini(b"RIFF", "fake-key", "hi")
        self.assertEqual(txt, "नमस्ते")
        self.assertEqual(
            captured[0].get("generationConfig"),
            {"thinkingConfig": {"thinkingLevel": "MINIMAL"}},
        )

    def test_deepgram_tts_keeps_roman_numbers_without_devanagari(self) -> None:
        raw = "3 kW package ₹58,000 ka hai"
        out = tts_service.normalize_for_speech(raw, language="hi", provider="deepgram")
        self.assertEqual(out, "3 kilowatt package 58,000 rupay ka hai")
        self.assertIsNone(tts_service._DEVANAGARI_RE.search(out))


if __name__ == "__main__":
    unittest.main()
