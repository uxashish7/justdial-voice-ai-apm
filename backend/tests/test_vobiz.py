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
        self.assertEqual(log_data["turns"][0]["latency"]["buffer_ms"], 50.0)
        self.assertIn("other_ms", log_data["turns"][0]["latency"])
        self.assertIn("tool_ms", log_data["turns"][0]["latency"])
        self.assertGreaterEqual(log_data["summary"]["turn_count"], 1)
        self.assertEqual(log_data["turns"][0]["speech"], "Add JD Sixer Pack Growth PIN 1234")
        self.assertIn("Added JD Sixer Pack Growth", log_data["turns"][0]["reply"])

    def test_cascaded_stream_over_ws_vobiz_streams_24k_and_logs_metrics(self) -> None:
        from app.telephony import cascaded_stream

        token = "tok_cascaded_stream_1"
        vobiz_bridge._put_ctx(token, {
            "engine": "cascaded_stream",
            "preset": "msme",
            "knowledge": "rag",
            "model_key": "gemini-flash",
            "asr_provider": "elevenlabs",
            "tts_provider": "deepgram",
            "voice": "aura-2-asteria-en",
            "asr_language": "en",
            "endpoint_ms": 250,
            "barge_in": "medium",
            "gemini_key": "gm-test",
            "elevenlabs_key": "el-test",
            "deepgram_key": "dg-test",
        })

        # Verify /telephony/answer returns <Stream> XML for cascaded_stream too
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        with TestClient(app) as client:
            r_ans = client.post(f"/telephony/answer?call_token={token}", headers=headers)
            self.assertEqual(r_ans.status_code, 200)
            stream_el = ET.fromstring(r_ans.text).find("Stream")
            self.assertIsNotNone(stream_el)
            self.assertIn("wss://", stream_el.text or "")

        # 30ms frames of 16 kHz PCM16: first silence (for greeting finish), then 10 loud speech frames (300ms)
        silence_frame = base64.b64encode(b"\x00\x00" * 480).decode("ascii")
        speech_frame = base64.b64encode((b"\xb8\x0b" * 480)).decode("ascii")  # sample value 3000 >> threshold

        async def fake_run_stream(req):
            yield {"type": "delta", "text": "JD Sixer Pack costs "}
            yield {"type": "delta", "text": "six thousand rupees per month. "}
            yield {"type": "delta", "text": "Annual plan saves twenty percent."}
            yield {
                "type": "done",
                "latency": {"rag_ms": 12.5, "llm_ttft_ms": 180.0, "llm_total_ms": 340.0, "tool_ms": 0.0},
                "meta": {"prompt_tokens": 710, "tool_calls": []},
            }

        def fake_synth(text, **kwargs):
            return {
                "audio": b"\x01\x02" * 600,  # 1200 bytes 24kHz PCM16
                "media_type": "audio/pcm;rate=24000",
                "voice": kwargs.get("voice") or "aura-2-asteria-en",
                "tts_ms": 95.0,
            }

        received_events: list[dict] = []
        with patch.object(cascaded_stream.asr_service, "transcribe", return_value={"text": "Tell me JD Sixer Pack price", "asr_ms": 140.0}), \
             patch.object(cascaded_stream, "run_stream", side_effect=fake_run_stream), \
             patch.object(cascaded_stream.tts_service, "synthesize", side_effect=fake_synth), \
             TestClient(app) as client:
            with client.websocket_connect(f"/ws/vobiz?call_token={token}") as ws:
                ws.send_json({
                    "event": "start",
                    "start": {"callId": "VOBIZ-CASC-1", "streamId": "STR-CASC"},
                })
                # Read greeting playAudio chunk
                greet_ev = ws.receive_json()
                self.assertEqual(greet_ev["event"], "playAudio")
                time.sleep(0.05)  # allow greeting playback window (~25ms) to finish
                ws.send_json({"event": "media", "media": {"payload": silence_frame}})
                for _ in range(10):
                    ws.send_json({"event": "media", "media": {"payload": speech_frame}})
                ws.send_json({"event": "stop"})
                for _ in range(12):
                    try:
                        received_events.append(ws.receive_json())
                    except Exception:
                        break

            log_data = client.get("/telephony/call_log?call_sid=VOBIZ-CASC-1").json()

        play_events = [e for e in received_events if e.get("event") == "playAudio"]
        self.assertGreaterEqual(len(play_events), 2)
        self.assertEqual(play_events[0]["media"]["contentType"], "audio/x-l16")
        self.assertEqual(play_events[0]["media"]["sampleRate"], 24000)

        self.assertEqual(len(log_data["turns"]), 1)
        t0 = log_data["turns"][0]
        self.assertEqual(t0["engine"], "cascaded_stream")
        self.assertEqual(t0["speech"], "Tell me JD Sixer Pack price")
        self.assertIn("six thousand rupees", t0["reply"])
        self.assertEqual(t0["latency"]["asr_ms"], 140.0)
        self.assertEqual(t0["latency"]["rag_ms"], 12.5)
        self.assertEqual(t0["latency"]["tts_ms"], 95.0)
        self.assertEqual(t0["latency"]["buffer_ms"], 50.0)
        self.assertIn("other_ms", t0["latency"])
        self.assertIn("endpoint_ms", t0["latency"])
        self.assertGreater(t0["latency"]["ttfa_ms"], 200.0)
        self.assertEqual(t0["meta"]["asr_provider"], "elevenlabs")
        self.assertEqual(t0["meta"]["tts_provider"], "deepgram")
        self.assertEqual(t0["meta"]["voice"], "aura-2-asteria-en")
        self.assertEqual(t0["meta"]["prompt_tokens"], 710)
        self.assertEqual(log_data["summary"]["cascaded_stream_p50_ttfa_ms"], t0["latency"]["ttfa_ms"])

    def test_pcm_rms_numpy_and_no_audioop_import(self) -> None:
        import inspect
        from app.telephony import cascaded_stream

        self.assertNotIn("audioop", inspect.getsource(cascaded_stream))
        self.assertNotIn("audioop", inspect.getsource(vobiz_bridge))
        self.assertEqual(cascaded_stream._pcm_rms(b""), 0.0)
        self.assertEqual(cascaded_stream._pcm_rms(b"\x00\x00" * 160), 0.0)
        rms = cascaded_stream._pcm_rms(b"\xb8\x0b" * 160)  # 3000 int16 amplitude
        self.assertAlmostEqual(rms, 3000.0, delta=0.5)

    def test_cascaded_stream_hinglish_greeting_and_tts_lang_across_journeys(self) -> None:
        from app.telephony import cascaded_stream

        token = "vobiz-cascaded-hinglish-test"
        vobiz_bridge._put_ctx(
            token,
            {
                "engine": "cascaded_stream",
                "preset": "msme",
                "lang_style": "hinglish",
                "asr_provider": "elevenlabs",
                "tts_provider": "elevenlabs",
                "asr_language": "auto",
                "voice": "Monika (Indian)",
                "system_prompt": (
                    "You are Justdial's Merchant Growth Voice Advisor. "
                    "Language & Reply Style: reply in natural conversational Hinglish using Devanagari script."
                ),
                "gemini_key": "gem-test",
                "elevenlabs_key": "el-test",
            },
        )
        silence_frame = base64.b64encode(b"\x00\x00" * 480).decode("ascii")
        speech_frame = base64.b64encode(b"\xb8\x0b" * 480).decode("ascii")

        async def fake_run_stream(req):
            yield {"type": "delta", "text": "नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है।"}
            yield {
                "type": "done",
                "latency": {"rag_ms": 10.0, "llm_ttft_ms": 120.0, "llm_total_ms": 200.0, "tool_ms": 0.0},
                "meta": {"prompt_tokens": 600, "tool_calls": []},
            }

        synth_calls: list[tuple[str, dict]] = []

        def fake_synth(text, **kwargs):
            synth_calls.append((text, dict(kwargs)))
            return {
                "audio": b"\x01\x02" * 600,
                "media_type": "audio/pcm;rate=24000",
                "voice": kwargs.get("voice") or "Monika (Indian)",
                "tts_ms": 50.0,
            }

        with patch.object(cascaded_stream.asr_service, "transcribe", return_value={"text": "JD Sixer Pack ka price bataiye", "asr_ms": 90.0}), \
             patch.object(cascaded_stream, "run_stream", side_effect=fake_run_stream), \
             patch.object(cascaded_stream.tts_service, "synthesize", side_effect=fake_synth), \
             TestClient(app) as client:
            with client.websocket_connect(f"/ws/vobiz?call_token={token}") as ws:
                ws.send_json({"event": "start", "start": {"callId": "VOBIZ-CASC-HI", "streamId": "STR-HI"}})
                greet_ev = ws.receive_json()
                self.assertEqual(greet_ev["event"], "playAudio")
                time.sleep(0.05)
                ws.send_json({"event": "media", "media": {"payload": silence_frame}})
                for _ in range(10):
                    ws.send_json({"event": "media", "media": {"payload": speech_frame}})
                ws.send_json({"event": "stop"})
                for _ in range(8):
                    try:
                        ws.receive_json()
                    except Exception:
                        break

        self.assertGreaterEqual(len(synth_calls), 2)
        greet_text, greet_kw = synth_calls[0]
        self.assertIn("नमस्ते! Justdial Voice AI में आपका स्वागत है", greet_text)
        self.assertEqual(greet_kw["language"], "hi")
        for _, turn_kw in synth_calls[1:]:
            self.assertEqual(turn_kw["language"], "hi")

    def test_cascaded_stream_turn_gen_drops_stale_audio_and_records_cancelled_turn(self) -> None:
        import asyncio
        from app.llm import orchestrator
        from app.tools import cart_store
        from app.telephony import cascaded_stream

        sid = "tel-barge-mem-1"
        orchestrator.reset_session(sid)
        cart_store.clear(sid)

        class _FakeWs:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def send_json(self, obj: dict) -> None:
                self.sent.append(obj)

        ws = _FakeWs()
        sess = cascaded_stream.CascadedStreamSession(
            vobiz_ws=ws,
            stream_id="STR-BARGE",
            canon_sid="CALL-BARGE",
            session_id=sid,
            ctx={"preset": "msme", "asr_provider": "elevenlabs", "tts_provider": "elevenlabs"},
            keys={"gemini": "g-key", "elevenlabs": "el-key"},
            presets=vobiz_bridge._PHONE_PRESETS,
            phone_rules=vobiz_bridge._PHONE_RULES,
            append_log=lambda *_: None,
            put_meta=lambda *_: None,
            est_cost_fn=lambda *_: 0.0,
        )

        async def _scenario() -> None:
            # 1. Stale turn_gen must send 0 playAudio chunks
            sess._turn_gen = 2
            chunks = await sess._send_play_audio(b"\x01\x02" * 1200, turn_gen=1)
            self.assertEqual(chunks, 0)
            self.assertEqual(ws.sent, [])

            # 2. Cancelling an in-flight turn records partial text + "[cancelled by the user]"
            async def slow_stream(req):
                yield {"type": "delta", "text": "JD Sixer Pack starts at"}
                await asyncio.sleep(5.0)

            with patch.object(cascaded_stream.asr_service, "transcribe", return_value={"text": "Tell me Sixer Pack price", "asr_ms": 50.0}), \
                 patch.object(cascaded_stream, "run_stream", side_effect=slow_stream), \
                 patch.object(cascaded_stream.tts_service, "synthesize", return_value={"audio": b"\x01\x02" * 600, "tts_ms": 20.0}):
                sess._turn_gen += 1
                gen = sess._turn_gen
                sess._active_turn = asyncio.create_task(sess._run_turn(b"\x00\x00" * 4800, turn_gen=gen))
                await asyncio.sleep(0.05)
                await sess._cancel_active_turn()
                self.assertEqual(sess._turn_gen, gen + 1)

        asyncio.run(_scenario())
        hist = orchestrator._STORE.get(sid).turns
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0].role, "user")
        self.assertEqual(hist[0].content, "Tell me Sixer Pack price")
        self.assertEqual(hist[1].role, "assistant")
        self.assertEqual(hist[1].content, "JD Sixer Pack starts at [cancelled by the user]")

    def test_cascaded_stream_truthful_waiting_cue_cached_and_spoken_on_slow_turn(self) -> None:
        import asyncio
        from app.telephony import cascaded_stream

        class _FakeWs:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def send_json(self, obj: dict) -> None:
                self.sent.append(obj)

        ws = _FakeWs()
        sess = cascaded_stream.CascadedStreamSession(
            vobiz_ws=ws,
            stream_id="STR-CUE",
            canon_sid="CALL-CUE",
            session_id="tel-cue-1",
            ctx={"preset": "msme", "lang_style": "hinglish", "asr_language": "auto", "asr_provider": "elevenlabs", "tts_provider": "elevenlabs"},
            keys={"gemini": "g-key", "elevenlabs": "el-key"},
            presets=vobiz_bridge._PHONE_PRESETS,
            phone_rules=vobiz_bridge._PHONE_RULES,
            append_log=lambda *_: None,
            put_meta=lambda *_: None,
            est_cost_fn=lambda *_: 0.0,
        )
        synth_phrases: list[tuple[str, str]] = []

        def fake_synth(text, **kwargs):
            synth_phrases.append((text, kwargs.get("language", "")))
            return {"audio": b"\x03\x04" * 600, "tts_ms": 20.0}

        async def slow_then_reply(req):
            await asyncio.sleep(0.08)
            yield {"type": "delta", "text": "नमस्ते! यह रहा जवाब।"}
            yield {"type": "done", "latency": {"rag_ms": 5.0}, "meta": {"prompt_tokens": 100, "tool_calls": []}}

        async def _scenario() -> None:
            with patch.object(cascaded_stream, "_WAIT_CUE_DELAY_SEC", 0.02), \
                 patch.object(cascaded_stream.asr_service, "transcribe", return_value={"text": "Price batao", "asr_ms": 40.0}), \
                 patch.object(cascaded_stream, "run_stream", side_effect=slow_then_reply), \
                 patch.object(cascaded_stream.tts_service, "synthesize", side_effect=fake_synth):
                # Warm cue twice to confirm in-memory session cache synthesizes once
                await sess._get_waiting_cue_audio("elevenlabs", "el-key", "hi", "Monika (Indian)")
                await sess._get_waiting_cue_audio("elevenlabs", "el-key", "hi", "Monika (Indian)")
                sess._turn_gen += 1
                await sess._run_turn(b"\x00\x00" * 4800, turn_gen=sess._turn_gen)

        asyncio.run(_scenario())
        cue_calls = [c for c in synth_phrases if "एक सेकंड, मैं चेक कर रही हूँ" in c[0]]
        self.assertEqual(len(cue_calls), 1)
        self.assertEqual(cue_calls[0][1], "hi")
        self.assertGreaterEqual(len(ws.sent), 2)  # cue audio + reply audio

    def test_gather_end_call_returns_hangup_xml_and_marks_ended(self) -> None:
        import asyncio
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        token = "tok_gather_end"
        vobiz_bridge._put_ctx(token, {"engine": "gather", "preset": "msme", "gemini_key": "g-test"})
        mock_res = {
            "text": "Dhanyawad! Namaste.",
            "meta": {"tool_calls": [{"name": "end_call", "ms": 0.5}], "prompt_tokens": 100},
            "latency": {"rag_ms": 5.0, "llm_total_ms": 100.0, "tool_ms": 0.5},
        }
        with patch.object(vobiz_bridge, "run_batch", return_value=mock_res) as m_batch, \
             patch.object(vobiz_bridge.tts_service, "synthesize", side_effect=RuntimeError("use speak")), \
             TestClient(app) as client:
            async def fake_batch(req):
                return mock_res
            m_batch.side_effect = fake_batch
            r1 = client.post(
                f"/telephony/gather?call_token={token}",
                data={"CallUUID": "CALL-GATHER-END", "Speech": "End this call"},
                headers=headers,
            )
            self.assertEqual(r1.status_code, 200)
            root1 = ET.fromstring(r1.text)
            redir = root1.find("Redirect")
            self.assertIsNotNone(redir)
            poll_url = (redir.text or "").replace(
                "https://justdial-voice-api-production.up.railway.app", ""
            )
            # Let background turn task finish
            time.sleep(0.05)
            r2 = client.post(poll_url, headers=headers)
            self.assertEqual(r2.status_code, 200)
            root2 = ET.fromstring(r2.text)
            self.assertIsNotNone(root2.find("Speak"))
            self.assertIsNotNone(root2.find("Hangup"))
            self.assertIsNone(root2.find("Gather"))
            log = client.get("/telephony/call_log?call_sid=CALL-GATHER-END").json()
            self.assertTrue(log["ended"])

    def test_cascaded_stream_end_call_waits_hangs_up_and_marks_ended(self) -> None:
        import asyncio
        from app.telephony import cascaded_stream

        class _FakeWs:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def send_json(self, obj: dict) -> None:
                self.sent.append(obj)

        ws = _FakeWs()
        meta_store: dict[str, dict] = {}
        logs: list[dict] = []
        hangups: list[str] = []

        def put_meta(sid: str, m: dict) -> None:
            meta_store[sid] = {**meta_store.get(sid, {}), **m}

        async def fake_hangup() -> None:
            hangups.append("CALL-CASC-END")
            put_meta("CALL-CASC-END", {"ended": True})

        sess = cascaded_stream.CascadedStreamSession(
            vobiz_ws=ws,
            stream_id="STR-END",
            canon_sid="CALL-CASC-END",
            session_id="tel-casc-end-1",
            ctx={"preset": "msme", "asr_provider": "elevenlabs", "tts_provider": "elevenlabs"},
            keys={"gemini": "g-key", "elevenlabs": "el-key"},
            presets=vobiz_bridge._PHONE_PRESETS,
            phone_rules=vobiz_bridge._PHONE_RULES,
            append_log=lambda _sid, rec: logs.append(rec),
            put_meta=put_meta,
            est_cost_fn=lambda *_: 0.0,
            hangup_fn=fake_hangup,
        )

        async def end_stream(req):
            yield {"type": "delta", "text": "Goodbye, have a great day."}
            yield {"type": "done", "latency": {"rag_ms": 5.0}, "meta": {"prompt_tokens": 120, "tool_calls": [{"name": "end_call", "ms": 0.4}]}}

        async def _scenario() -> None:
            with patch.object(cascaded_stream.asr_service, "transcribe", return_value={"text": "Please end this call", "asr_ms": 40.0}), \
                 patch.object(cascaded_stream, "run_stream", side_effect=end_stream), \
                 patch.object(cascaded_stream.tts_service, "synthesize", return_value={"audio": b"\x01\x02" * 600, "tts_ms": 15.0}):
                await sess._run_turn(b"\x00\x00" * 4800, turn_gen=sess._turn_gen)

        asyncio.run(_scenario())
        self.assertTrue(sess._end_requested)
        self.assertEqual(hangups, ["CALL-CASC-END"])
        self.assertTrue(meta_store["CALL-CASC-END"]["ended"])
        self.assertIn("end_call", logs[-1]["tools"])


if __name__ == "__main__":
    unittest.main()
