"""Unit tests for Vobiz <Stream> XML and /ws/vobiz bidirectional WebSocket relay."""
from __future__ import annotations

import base64
import json
import time
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.telephony import vobiz_bridge
from app.tools import cart_store, jd_ops_store


class _FakeGeminiWS:
    """In-memory mock Gemini Live WebSocket implementing async context + recv/send."""

    def __init__(self, script: list[dict]) -> None:
        self.sent: list[dict] = []
        self._incoming: list[str] = [json.dumps(ev) for ev in script]
        self._idx = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if self._idx == 0:
            self._idx += 1
            return json.dumps({"setupComplete": {}})
        raise RuntimeError("Unexpected direct recv after setup")

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._idx - 1 < len(self._incoming):
            item = self._incoming[self._idx - 1]
            self._idx += 1
            return item
        # Hold briefly so upstream media sends can complete before closing cleanly
        import asyncio
        await asyncio.sleep(0.15)
        raise StopAsyncIteration


class VobizStreamTests(unittest.TestCase):
    def setUp(self) -> None:
        cart_store.clear("tel-VOBIZ-CALL-1")
        jd_ops_store.clear_ops("tel-VOBIZ-CALL-1")

    def test_answer_returns_stream_xml_and_wss_url(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        with patch.dict("os.environ", {"VOBIZ_MODE": "stream"}, clear=False):
            with TestClient(app) as client:
                st = client.get("/telephony/status").json()
                self.assertEqual(st["mode"], "stream")

                r = client.post(
                    "/telephony/answer?call_token=tok_abc",
                    data={"CallUUID": "VOBIZ-CALL-1"},
                    headers=headers,
                )
        self.assertEqual(r.status_code, 200)
        root = ET.fromstring(r.text)
        stream = root.find("Stream")
        self.assertIsNotNone(stream)
        self.assertEqual(stream.attrib["bidirectional"], "true")
        self.assertEqual(stream.attrib["keepCallAlive"], "true")
        self.assertEqual(stream.attrib["contentType"], "audio/x-l16;rate=16000")
        self.assertEqual(
            (stream.text or "").strip(),
            "wss://justdial-voice-api-production.up.railway.app/ws/vobiz?call_token=tok_abc",
        )

    def test_ws_vobiz_media_play_audio_clear_audio_and_pin_gate(self) -> None:
        token = "tok_vobiz_ws_test"
        vobiz_bridge._put_ctx(token, {
            "preset": "msme",
            "knowledge": "rag",
            "gemini_key": "fake-gem-key",
            "voice": "Aoede",
        })

        # 6000 bytes of 24 kHz PCM16 -> expects 3 playAudio chunks (2400 + 2400 + 1200 bytes)
        pcm_24k = b"\x01\x02" * 3000
        script = [
            # 1) Caller tries to add to cart before verifying PIN -> blocked by gate
            {"toolCall": {"functionCalls": [{"id": "tc1", "name": "add_to_cart", "args": {"product": "JD Sixer Pack", "tier": "Growth"}}]}},
            # 2) Caller provides demo PIN 1234 -> unlocked, then add_to_cart succeeds
            {"toolCall": {"functionCalls": [{"id": "tc2", "name": "verify_caller_pin", "args": {"pin": "1234"}}]}},
            {"toolCall": {"functionCalls": [{"id": "tc3", "name": "add_to_cart", "args": {"product": "JD Sixer Pack", "tier": "Growth"}}]}},
            {"serverContent": {"generationComplete": True, "turnComplete": True}},
            # 3) Audio reply + transcripts + barge-in interrupted -> clearAudio
            {"serverContent": {"inputTranscription": {"text": "Add JD Sixer Pack Growth PIN 1234"}}},
            {"serverContent": {
                "outputTranscription": {"text": "Added JD Sixer Pack Growth to your cart."},
                "modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(pcm_24k).decode("ascii")}}]},
            }},
            {"serverContent": {"turnComplete": True}},
            {"serverContent": {"interrupted": True}},
        ]
        fake_gws = _FakeGeminiWS(script)

        def fake_connect(*args, **kwargs):
            return fake_gws

        pcm_16k_in = base64.b64encode(b"\x10\x20" * 1600).decode("ascii")
        received_events: list[dict] = []

        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "1234"}), \
             patch.object(vobiz_bridge.websockets, "connect", side_effect=fake_connect), \
             TestClient(app) as client:
            with client.websocket_connect(f"/ws/vobiz?call_token={token}") as ws:
                ws.send_json({
                    "event": "start",
                    "start": {"callId": "VOBIZ-CALL-1", "streamId": "STR-99"},
                })
                ws.send_json({"event": "media", "media": {"payload": pcm_16k_in}})
                for _ in range(10):
                    try:
                        ev = ws.receive_json()
                        received_events.append(ev)
                        if ev.get("event") == "clearAudio":
                            break
                    except Exception:
                        break

            # Verify /telephony/call_log + cart state reflect tool calls & transcripts
            deadline = time.time() + 1.0
            log_data = {}
            while time.time() < deadline:
                log_data = client.get("/telephony/call_log?call_sid=VOBIZ-CALL-1").json()
                if log_data.get("turns"):
                    break
                time.sleep(0.02)

        # Verify Gemini setup included verify_caller_pin + 14 other tools
        setup_tools = fake_gws.sent[0]["setup"]["tools"][0]["function_declarations"]
        tool_names = {t["name"] for t in setup_tools}
        self.assertIn("verify_caller_pin", tool_names)
        self.assertIn("add_to_cart", tool_names)
        self.assertGreaterEqual(len(tool_names), 15)

        # Verify 16 kHz media forwarded as realtimeInput.audio
        audio_sent = [m for m in fake_gws.sent if "realtimeInput" in m]
        self.assertGreaterEqual(len(audio_sent), 1)
        self.assertEqual(audio_sent[0]["realtimeInput"]["audio"]["mimeType"], "audio/pcm;rate=16000")
        self.assertEqual(audio_sent[0]["realtimeInput"]["audio"]["data"], pcm_16k_in)

        # Verify tool gate blocked before PIN, allowed after PIN
        tool_resps = [m["toolResponse"]["functionResponses"][0]["response"]["result"] for m in fake_gws.sent if "toolResponse" in m]
        self.assertTrue(tool_resps[0].get("auth_required"))
        self.assertTrue(tool_resps[1].get("verified"))
        self.assertIn("added", tool_resps[2])

        # Verify 24 kHz playAudio chunking + clearAudio
        play_events = [e for e in received_events if e.get("event") == "playAudio"]
        self.assertEqual(len(play_events), 3)
        for pe in play_events:
            self.assertEqual(pe["streamId"], "STR-99")
            self.assertEqual(pe["media"]["contentType"], "audio/x-l16")
            self.assertEqual(pe["media"]["sampleRate"], 24000)
        reconstructed = b"".join(base64.b64decode(pe["media"]["payload"]) for pe in play_events)
        self.assertEqual(reconstructed, pcm_24k)

        clear_events = [e for e in received_events if e.get("event") == "clearAudio"]
        self.assertEqual(len(clear_events), 1)
        self.assertEqual(clear_events[0]["streamId"], "STR-99")

        # Verify call_log mirrored transcripts, tools, verified state, cart, and latency telemetry
        self.assertTrue(log_data.get("verified"))
        self.assertEqual(log_data["cart"]["count"], 1)
        self.assertGreaterEqual(len(log_data["turns"]), 1)
        self.assertEqual(log_data["turns"][0]["engine"], "stream")
        self.assertEqual(log_data["turns"][0]["latency"]["audio_chunks"], 3)
        self.assertIn("tool_ms", log_data["turns"][0]["latency"])
        self.assertGreaterEqual(log_data["summary"]["turn_count"], 1)
        self.assertEqual(log_data["turns"][0]["speech"], "Add JD Sixer Pack Growth PIN 1234")
        self.assertIn("Added JD Sixer Pack Growth", log_data["turns"][0]["reply"])


if __name__ == "__main__":
    unittest.main()
