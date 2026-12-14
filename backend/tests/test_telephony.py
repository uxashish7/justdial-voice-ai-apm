"""Unit tests for phone caller PIN gate and Vobiz Gather/Play/Speak telephony bridge."""
from __future__ import annotations

import time
import unittest
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.telephony import vobiz_bridge
from app.tools import cart_store, jd_ops_store, registry as tools_registry


class TelephonyTests(unittest.TestCase):
    def setUp(self) -> None:
        cart_store.clear("tel-CA100")
        jd_ops_store.clear_ops("tel-CA100")
        cart_store.clear("voice-web1")
        jd_ops_store.clear_ops("voice-web1")

    def test_caller_pin_gate_and_web_sessions(self) -> None:
        # Read-only lookup works on tel- session before PIN verification
        res_ro = tools_registry.dispatch(
            "lookup_verified_quotes", {"city": "Pune", "category": "solar"}, "tel-CA100"
        )
        self.assertGreaterEqual(res_ro.get("count", 0), 1)

        # Write tools are blocked on tel- sessions before PIN verification
        res_cart = tools_registry.dispatch(
            "add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth"}, "tel-CA100"
        )
        self.assertTrue(res_cart.get("auth_required"))

        res_tkt = tools_registry.dispatch(
            "create_support_ticket",
            {"business_name": "Royal Electronics", "issue_type": "billing_dispute", "summary": "Overcharged"},
            "tel-CA100",
        )
        self.assertTrue(res_tkt.get("auth_required"))

        # Wrong PIN stays locked; valid PIN unlocks writes
        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "1234"}):
            bad_pin = tools_registry.dispatch("verify_caller_pin", {"pin": "9999"}, "tel-CA100")
            self.assertFalse(bad_pin.get("verified"))
            ok_pin = tools_registry.dispatch("verify_caller_pin", {"pin": "1 2 3 4"}, "tel-CA100")
            self.assertTrue(ok_pin.get("verified"))

        res_cart_ok = tools_registry.dispatch(
            "add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth"}, "tel-CA100"
        )
        self.assertIn("added", res_cart_ok)

        # Web sessions (voice- / pg-) remain unrestricted
        web_res = tools_registry.dispatch(
            "add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth"}, "voice-web1"
        )
        self.assertIn("added", web_res)

    def test_vobiz_answer_gather_poll_and_audio_clip(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        fake_mp3 = b"ID3-fake-mp3-bytes"
        with patch.dict("os.environ", {"VOBIZ_MODE": "gather"}), TestClient(app) as client:
            with patch.object(
                vobiz_bridge.tts_service,
                "synthesize",
                return_value={"audio": fake_mp3, "media_type": "audio/mpeg", "voice": "Sarah", "tts_ms": 12.0},
            ):
                r_ans = client.post(
                    "/telephony/answer",
                    data={"CallUUID": "CA100", "RequestUUID": "REQ100"},
                    headers={**headers, "x-elevenlabs-key": "el-test"},
                )
                self.assertEqual(r_ans.status_code, 200)
                root = ET.fromstring(r_ans.text)
                gather = root.find("Gather")
                self.assertIsNotNone(gather)
                self.assertEqual(gather.attrib["inputType"], "speech")
                self.assertTrue(gather.attrib["action"].startswith("https://"))
                play = gather.find("Play")
                self.assertIsNotNone(play)
                self.assertTrue(play.text.startswith("https://justdial-voice-api-production.up.railway.app/telephony/audio/"))

                clip_path = urlparse(play.text).path
                r_head = client.head(clip_path)
                self.assertEqual(r_head.status_code, 200)
                self.assertEqual(r_head.headers["content-type"], "audio/mpeg")
                self.assertEqual(r_head.headers["content-length"], str(len(fake_mp3)))

                r_audio = client.get(clip_path)
                self.assertEqual(r_audio.status_code, 200)
                self.assertEqual(r_audio.content, fake_mp3)

                fake_chat = {
                    "text": "JD Sixer Pack starts at 6000 rupees per month.",
                    "meta": {"tool_calls": [{"name": "product_info", "ms": 1.2}]},
                }
                with patch.object(vobiz_bridge, "run_batch", AsyncMock(return_value=fake_chat)):
                    r_gath = client.post(
                        "/telephony/gather",
                        data={"CallUUID": "CA100", "RequestUUID": "REQ100", "Speech": "Tell me JD Sixer Pack price"},
                        headers={**headers, "x-elevenlabs-key": "el-test", "x-gemini-key": "gm-test"},
                    )
                    self.assertEqual(r_gath.status_code, 200)
                    p_root = ET.fromstring(r_gath.text)
                    self.assertIsNotNone(p_root.find("Wait"))
                    redir = p_root.find("Redirect")
                    self.assertIsNotNone(redir)
                    self.assertIn("/telephony/poll?", redir.text or "")

                    poll_parsed = urlparse(redir.text or "")
                    poll_path = f"{poll_parsed.path}?{poll_parsed.query}"

                    deadline = time.time() + 2.0
                    r_poll = None
                    while time.time() < deadline:
                        r_poll = client.post(poll_path, headers=headers)
                        if "<Gather" in r_poll.text:
                            break
                        time.sleep(0.02)

                self.assertIsNotNone(r_poll)
                self.assertEqual(r_poll.status_code, 200)
                g_root = ET.fromstring(r_poll.text)
                g_el = g_root.find("Gather")
                self.assertIsNotNone(g_el)
                self.assertTrue(g_el.attrib["action"].startswith("https://"))
                self.assertIsNotNone(g_el.find("Play"))

            # Verify both CallUUID and RequestUUID resolve to the same call log
            r_log = client.get("/telephony/call_log", params={"call_sid": "REQ100"})
            self.assertEqual(r_log.status_code, 200)
            log_data = r_log.json()
            self.assertEqual(log_data["call_sid"], "CA100")
            self.assertEqual(len(log_data["turns"]), 1)
            self.assertEqual(log_data["turns"][0]["tools"], ["product_info"])

    def test_poll_returns_wait_redirect_while_pending_then_gather_when_done(self) -> None:
        client = TestClient(app)
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        turn_id = "turn_pending_vobiz"
        vobiz_bridge._put_turn(turn_id, {"status": "pending", "gather_lang": "hi-IN"})

        r_pending = client.post(f"/telephony/poll?turn_id={turn_id}&attempt=1", headers=headers)
        self.assertEqual(r_pending.status_code, 200)
        p_root = ET.fromstring(r_pending.text)
        self.assertIsNotNone(p_root.find("Wait"))
        redir = p_root.find("Redirect")
        self.assertIsNotNone(redir)
        self.assertIn("attempt=2", redir.text or "")

        clip_id = vobiz_bridge._put_clip(b"MP3")
        vobiz_bridge._put_turn(
            turn_id,
            {
                "status": "done",
                "gather_lang": "hi-IN",
                "inner": f"<Play>https://justdial-voice-api-production.up.railway.app/telephony/audio/{clip_id}.mp3</Play>",
            },
        )
        r_done = client.post(f"/telephony/poll?turn_id={turn_id}&attempt=2", headers=headers)
        self.assertEqual(r_done.status_code, 200)
        d_root = ET.fromstring(r_done.text)
        gather = d_root.find("Gather")
        self.assertIsNotNone(gather)
        self.assertEqual(gather.attrib["language"], "hi-IN")
        self.assertIsNotNone(gather.find("Play"))

    def test_vobiz_outbound_call_uses_call_token_without_key_leak(self) -> None:
        client = TestClient(app)
        posted: list[dict] = []

        class FakeVobizResp:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {"api_id": "api-1", "request_uuid": "VOBIZ-REQ-999", "message": "Call fired"}

        async def fake_post(url: str, headers=None, json=None):
            posted.append({"url": url, "headers": dict(headers or {}), "json": dict(json or {})})
            return FakeVobizResp()

        mock_http = AsyncMock()
        mock_http.post = AsyncMock(side_effect=fake_post)

        secret_gem = "AIzaTestSecretNeverLeakInAnswerUrl"
        with patch.object(vobiz_bridge._HTTP, "get", return_value=mock_http):
            r = client.post(
                "/telephony/call",
                json={"to_number": "+919876543210", "preset": "hinglish", "knowledge": "rag"},
                headers={
                    "host": "justdial-voice-api-production.up.railway.app",
                    "x-forwarded-proto": "https",
                    "x-gemini-key": secret_gem,
                    "x-vobiz-auth-id": "MA_TEST_ID",
                    "x-vobiz-auth-token": "vobiz_tok",
                    "x-vobiz-from": "+918064264631",
                },
            )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["call_sid"], "VOBIZ-REQ-999")
        self.assertEqual(body["provider"], "vobiz")
        self.assertEqual(posted[0]["url"], "https://api.vobiz.ai/api/v1/Account/MA_TEST_ID/Call/")
        self.assertEqual(posted[0]["headers"]["X-Auth-ID"], "MA_TEST_ID")
        self.assertEqual(posted[0]["headers"]["X-Auth-Token"], "vobiz_tok")
        answer_url = posted[0]["json"]["answer_url"]
        self.assertTrue(answer_url.startswith("https://justdial-voice-api-production.up.railway.app/telephony/answer?call_token="))
        self.assertNotIn(secret_gem, answer_url)
        token = answer_url.split("call_token=", 1)[1]
        self.assertEqual(vobiz_bridge._get_ctx(token)["gemini_key"], secret_gem)

    def test_empty_speech_returns_200_reprompt(self) -> None:
        client = TestClient(app)
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        with patch.object(vobiz_bridge, "run_batch", AsyncMock()) as mock_batch, \
             patch.object(vobiz_bridge.tts_service, "synthesize", side_effect=RuntimeError("no tts")):
            r = client.post("/telephony/gather", data={"CallUUID": "CA200", "Speech": "   "}, headers=headers)
        self.assertEqual(r.status_code, 200)
        mock_batch.assert_not_called()
        root = ET.fromstring(r.text)
        gather = root.find("Gather")
        self.assertIsNotNone(gather)
        speak = gather.find("Speak")
        self.assertIsNotNone(speak)
        self.assertEqual(speak.attrib["language"], "en-IN")
        self.assertIn("didn't catch that", speak.text or "")

    def test_xml_escaping_for_special_chars_and_token_ttl_refresh(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        token = "tok_refresh_vobiz"
        vobiz_bridge._put_ctx(token, {"preset": "msme", "gemini_key": "gm-test"})
        with vobiz_bridge._LOCK:
            exp_before = vobiz_bridge._CALL_CONTEXTS[token][0]
            vobiz_bridge._CALL_CONTEXTS[token] = (exp_before - 100.0, vobiz_bridge._CALL_CONTEXTS[token][1])
            stale_exp = vobiz_bridge._CALL_CONTEXTS[token][0]

        tricky_reply = "JD Verified & JD Trust <tier> > 99% 'safe' \"ok\""
        with patch.dict("os.environ", {"VOBIZ_MODE": "gather"}), TestClient(app) as client:
            with patch.object(
                vobiz_bridge,
                "run_batch",
                AsyncMock(return_value={"text": tricky_reply, "meta": {"tool_calls": []}}),
            ):
                with patch.object(vobiz_bridge.tts_service, "synthesize", side_effect=RuntimeError("no tts")):
                    r = client.post(
                        f"/telephony/gather?call_token={token}",
                        data={"CallUUID": "CA300", "Speech": "Explain badges"},
                        headers=headers,
                    )
                    self.assertEqual(r.status_code, 200)
                    redir = ET.fromstring(r.text).find("Redirect")
                    poll_parsed = urlparse(redir.text or "")
                    poll_path = f"{poll_parsed.path}?{poll_parsed.query}"
                    deadline = time.time() + 2.0
                    r_poll = None
                    while time.time() < deadline:
                        r_poll = client.post(poll_path, headers=headers)
                        if "<Gather" in r_poll.text:
                            break
                        time.sleep(0.02)
        self.assertIsNotNone(r_poll)
        self.assertEqual(r_poll.status_code, 200)
        root = ET.fromstring(r_poll.text)
        speak = root.find("./Gather/Speak")
        self.assertIsNotNone(speak)
        self.assertEqual(speak.text, tricky_reply)
        with vobiz_bridge._LOCK:
            refreshed_exp = vobiz_bridge._CALL_CONTEXTS[token][0]
        self.assertGreater(refreshed_exp, stale_exp)
        self.assertEqual(vobiz_bridge._TTL_SEC, 900.0)

    def test_gather_unexpected_error_returns_200_snag_xml(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        with patch.dict("os.environ", {"VOBIZ_MODE": "gather"}), TestClient(app) as client:
            with patch.object(vobiz_bridge, "run_batch", AsyncMock(side_effect=RuntimeError("boom"))):
                r = client.post(
                    "/telephony/gather",
                    data={"CallUUID": "CA400", "Speech": "Hello"},
                    headers=headers,
                )
                self.assertEqual(r.status_code, 200)
                redir = ET.fromstring(r.text).find("Redirect")
                poll_parsed = urlparse(redir.text or "")
                poll_path = f"{poll_parsed.path}?{poll_parsed.query}"
                deadline = time.time() + 2.0
                r_poll = None
                while time.time() < deadline:
                    r_poll = client.post(poll_path, headers=headers)
                    if "<Gather" in r_poll.text:
                        break
                    time.sleep(0.02)
        self.assertIsNotNone(r_poll)
        self.assertEqual(r_poll.status_code, 200)
        root = ET.fromstring(r_poll.text)
        speak = root.find("./Gather/Speak")
        self.assertIsNotNone(speak)
        self.assertIn("quick snag", speak.text or "")

    def test_per_call_engine_switch_and_inbound_profile(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        token = "tok_engine_switch"
        vobiz_bridge._put_ctx(token, {"engine": "gather", "preset": "support", "gemini_key": "gm-test"})
        try:
            with patch.dict("os.environ", {"VOBIZ_MODE": "stream", "INBOUND_ADMIN_KEY": "", "VOBIZ_AUTH_TOKEN": ""}), TestClient(app) as client:
                with patch.object(vobiz_bridge.tts_service, "synthesize", side_effect=RuntimeError("skip")):
                    r = client.post(f"/telephony/answer?call_token={token}", headers=headers)
                    self.assertEqual(r.status_code, 200)
                    self.assertIsNotNone(ET.fromstring(r.text).find("Gather"))

                    r_set = client.post(
                        "/telephony/inbound_config",
                        json={"engine": "gather", "preset": "hinglish", "asr_language": "hi"},
                    )
                    self.assertEqual(r_set.status_code, 200)
                    self.assertTrue(r_set.json()["active"])

                    st = client.get("/telephony/status").json()
                    self.assertEqual(st["mode"], "gather")
                    self.assertEqual(st["inbound_profile"]["preset"], "hinglish")

                    r_in = client.post("/telephony/answer", headers=headers)
                    gather_el = ET.fromstring(r_in.text).find("Gather")
                    self.assertIsNotNone(gather_el)
                    self.assertEqual(gather_el.attrib.get("language"), "hi-IN")

                    client.delete("/telephony/inbound_config")
                    r_def = client.post("/telephony/answer", headers=headers)
                    self.assertIsNotNone(ET.fromstring(r_def.text).find("Stream"))
        finally:
            vobiz_bridge._set_inbound_profile({})

    def test_gather_call_log_telemetry_summary_and_tools_override(self) -> None:
        headers = {"host": "justdial-voice-api-production.up.railway.app", "x-forwarded-proto": "https"}
        token = "tok_telemetry_test"
        vobiz_bridge._put_ctx(token, {
            "engine": "gather",
            "preset": "msme",
            "knowledge": "rag",
            "model_key": "gemini-flash",
            "tts_provider": "elevenlabs",
            "tools_enabled": False,
            "system_prompt": "Be super brief.",
            "top_k": 2,
            "gemini_key": "gm-test",
            "elevenlabs_key": "el-test",
        })
        captured_reqs = []

        async def fake_batch(req):
            captured_reqs.append(req)
            return {
                "text": "JD Verified costs twelve thousand rupees per year.",
                "meta": {"prompt_tokens": 680, "tool_calls": []},
                "latency": {"rag_ms": 14.0, "llm_total_ms": 420.0, "tool_ms": 0.0},
            }

        with TestClient(app) as client:
            with patch.object(vobiz_bridge, "run_batch", side_effect=fake_batch), \
                 patch.object(
                     vobiz_bridge.tts_service,
                     "synthesize",
                     return_value={"audio": b"ID3-mp3", "media_type": "audio/mpeg", "tts_ms": 310.0},
                 ):
                r = client.post(
                    f"/telephony/gather?call_token={token}",
                    data={"CallUUID": "CA_TELEMETRY_1", "Speech": "Tell me JD Verified price"},
                    headers=headers,
                )
                self.assertEqual(r.status_code, 200)
                poll_parsed = urlparse(ET.fromstring(r.text).find("Redirect").text or "")
                poll_path = f"{poll_parsed.path}?{poll_parsed.query}"
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    rp = client.post(poll_path, headers=headers)
                    if "<Gather" in rp.text:
                        break
                    time.sleep(0.02)

            log = client.get("/telephony/call_log?call_sid=CA_TELEMETRY_1").json()

        self.assertFalse(captured_reqs[0].tools_enabled)
        self.assertIn("Be super brief.", captured_reqs[0].system_prompt)
        self.assertEqual(captured_reqs[0].top_k, 2)
        self.assertEqual(len(log["turns"]), 1)
        t0 = log["turns"][0]
        self.assertEqual(t0["engine"], "gather")
        self.assertEqual(t0["latency"]["rag_ms"], 14.0)
        self.assertEqual(t0["latency"]["llm_ms"], 420.0)
        self.assertEqual(t0["latency"]["tts_ms"], 310.0)
        self.assertGreater(t0["latency"]["ttfa_ms"], 700.0)
        self.assertEqual(t0["meta"]["prompt_tokens"], 680)
        self.assertGreater(t0["meta"]["cost_inr_per_1k"], 0.0)
        self.assertEqual(log["summary"]["turn_count"], 1)
        self.assertEqual(log["summary"]["gather_p50_ttfa_ms"], t0["latency"]["ttfa_ms"])
        self.assertEqual(log["summary"]["avg_prompt_tokens"], 680.0)

    def test_spoken_hindi_english_pin_parsing_and_no_1234_leak(self) -> None:
        from app.tools import registry as tools_registry

        pin_spec = tools_registry._BY_NAME["verify_caller_pin"]
        self.assertNotIn("1234", pin_spec.parameters["properties"]["pin"]["description"])

        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "4030"}):
            blocked = tools_registry.dispatch("qualify_and_log_lead", {"caller_name": "Ashish"}, "tel-pin-word-1")
            self.assertTrue(blocked.get("auth_required"))
            self.assertNotIn("1234", blocked.get("error", ""))

            bad = tools_registry.dispatch("verify_caller_pin", {"pin": "एक दो तीन चार"}, "tel-pin-word-1")
            self.assertFalse(bad.get("verified"))
            self.assertNotIn("1234", bad.get("error", ""))

            ok_hi = tools_registry.dispatch("verify_caller_pin", {"pin": "चार शून्य तीन शून्य"}, "tel-pin-word-1")
            self.assertTrue(ok_hi.get("verified"))

            ok_en = tools_registry.dispatch("verify_caller_pin", {"pin": "four zero three zero"}, "tel-pin-word-2")
            self.assertTrue(ok_en.get("verified"))

    def test_spoken_pin_indian_stt_variants(self) -> None:
        from app.tools import handlers

        variants = [
            "40 30",
            "40-30",
            "4,030",
            "forty thirty",
            "four oh three oh",
            "four zero three zero",
            "चार जीरो तीन जीरो",
            "चार ज़ीरो तीन ज़ीरो",
            "चार शुन्य तीन शुन्य",
            "चालीस तीस",
            "चार हज़ार तीस",
            "४०३०",
        ]
        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "4030"}):
            for idx, v in enumerate(variants):
                sid = f"tel-stt-var-{idx}"
                res = handlers.verify_caller_pin(sid, v)
                self.assertTrue(res.get("verified"), f"Failed variant {v!r}: {res}")

    def test_inbound_key_isolation_and_cascaded_fallback(self) -> None:
        env = {
            "GEMINI_API_KEY": "",
            "OPENAI_API_KEY": "",
            "ELEVENLABS_API_KEY": "",
            "DEEPGRAM_API_KEY": "",
            "INBOUND_GEMINI_API_KEY": "inb-gemini-only",
        }
        with patch.dict("os.environ", env), TestClient(app) as client:
            health = client.get("/health").json()
            status = client.get("/telephony/status").json()
        self.assertFalse(health["keys_env"]["gemini"])
        self.assertTrue(status["gemini_env_ready"])

        with patch.dict("os.environ", env):
            # Inbound cascaded_stream without ElevenLabs/Deepgram keys falls back to stream
            self.assertEqual(vobiz_bridge._resolve_inbound_engine({}, "cascaded_stream", ""), "stream")
            # Outbound call_token keeps cascaded_stream (browser headers supply keys)
            self.assertEqual(
                vobiz_bridge._resolve_inbound_engine({"deepgram_key": "dg"}, "cascaded_stream", "tok1"),
                "cascaded_stream",
            )

    def test_qualify_and_log_lead_rejects_placeholder_names(self) -> None:
        from app.tools import handlers

        sid = "tel-lead-guard"
        jd_ops_store.clear_ops(sid)
        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "4030"}):
            handlers.verify_caller_pin(sid, "4030")
            for bad_name in ("Caller", "पुणे ग्राहक", "ग्राहक"):
                res = tools_registry.dispatch(
                    "qualify_and_log_lead",
                    {
                        "caller_name": bad_name,
                        "category": "Solar Panels",
                        "city_pincode": "Pune",
                        "requirement": "3 kW solar panel",
                        "urgency": "high",
                    },
                    sid,
                )
                self.assertEqual(res.get("missing_field"), "caller_name")
                self.assertIn("Real caller name required", res.get("error", ""))
                self.assertEqual(jd_ops_store.get_leads(sid), [])

            ok = tools_registry.dispatch(
                "qualify_and_log_lead",
                {
                    "caller_name": "Ashish",
                    "category": "Solar Panels",
                    "city_pincode": "Pune",
                    "requirement": "3 kW solar panel",
                    "urgency": "high",
                },
                sid,
            )
            self.assertIn("lead_id", ok)
            self.assertEqual(len(jd_ops_store.get_leads(sid)), 1)
        jd_ops_store.clear_ops(sid)

    def test_orchestrator_skip_summary_bypasses_llm(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from app.latency import Latency
        from app.llm import history, orchestrator
        from app.llm.providers.base import Message

        session = history.Session(
            turns=tuple(Message("user", f"m{i}") for i in range(12))
        )
        older = list(session.turns[:6])
        self.assertTrue(history.needs_summary(session, older))

        mock_prov = SimpleNamespace(
            complete=AsyncMock(return_value=SimpleNamespace(text="Summary text"))
        )
        mock_spec = SimpleNamespace(provider="gemini", model_id="gemini-2.5-flash-lite")

        async def _run() -> None:
            with patch.object(orchestrator, "_provider_for", return_value=(mock_prov, mock_spec)) as pf:
                req_skip = orchestrator.ChatRequest(
                    session_id="tel-skip-sum",
                    message="next turn",
                    keys={"gemini": "test-key"},
                    skip_summary=True,
                )
                out_skip = await orchestrator._ensure_summary(req_skip, session, older, Latency())
                self.assertEqual(out_skip, session)
                pf.assert_not_called()
                mock_prov.complete.assert_not_called()

                req_noskip = orchestrator.ChatRequest(
                    session_id="tel-skip-sum",
                    message="next turn",
                    keys={"gemini": "test-key"},
                    skip_summary=False,
                )
                out_noskip = await orchestrator._ensure_summary(req_noskip, session, older, Latency())
                self.assertEqual(out_noskip.summary, "Summary text")
                pf.assert_called_once()
                mock_prov.complete.assert_awaited_once()

        asyncio.run(_run())
        orchestrator.reset_session("tel-skip-sum")

    def test_inbound_config_admin_guard(self) -> None:
        vobiz_bridge._set_inbound_profile({})
        payload = {"engine": "stream", "preset": "msme", "knowledge": "rag", "model_key": "gemini-flash"}
        with patch.dict("os.environ", {"INBOUND_ADMIN_KEY": "adm-secret", "VOBIZ_AUTH_TOKEN": "vob-secret"}), \
             TestClient(app) as client:
            r_no_hdr = client.post("/telephony/inbound_config", json=payload)
            self.assertEqual(r_no_hdr.status_code, 403)
            self.assertIn("Inbound admin key", r_no_hdr.json().get("error", ""))

            r_bad_hdr = client.delete("/telephony/inbound_config", headers={"X-Inbound-Admin-Key": "wrong"})
            self.assertEqual(r_bad_hdr.status_code, 403)

            r_ok_adm = client.post(
                "/telephony/inbound_config",
                json=payload,
                headers={"X-Inbound-Admin-Key": "adm-secret"},
            )
            self.assertEqual(r_ok_adm.status_code, 200)
            self.assertTrue(r_ok_adm.json().get("active"))

            # When only VOBIZ_AUTH_TOKEN is set, X-Vobiz-Auth-Token header also authorizes
            r_del = client.delete("/telephony/inbound_config", headers={"X-Inbound-Admin-Key": "adm-secret"})
            self.assertEqual(r_del.status_code, 200)
            self.assertFalse(r_del.json().get("active"))

        with patch.dict("os.environ", {"INBOUND_ADMIN_KEY": "", "VOBIZ_AUTH_TOKEN": "vob-only"}), \
             TestClient(app) as client:
            self.assertEqual(client.post("/telephony/inbound_config", json=payload).status_code, 403)
            ok = client.post(
                "/telephony/inbound_config",
                json=payload,
                headers={"X-Vobiz-Auth-Token": "vob-only"},
            )
            self.assertEqual(ok.status_code, 200)
            client.delete("/telephony/inbound_config", headers={"X-Vobiz-Auth-Token": "vob-only"})
        vobiz_bridge._set_inbound_profile({})

    def test_create_support_ticket_rejects_placeholder_business_names(self) -> None:
        from app.tools import handlers

        sid = "tel-tkt-guard"
        jd_ops_store.clear_ops(sid)
        with patch.dict("os.environ", {"PHONE_DEMO_PIN": "4030"}):
            handlers.verify_caller_pin(sid, "4030")
            for bad in ("Caller Business", "ग्राहक", ""):
                res = tools_registry.dispatch(
                    "create_support_ticket",
                    {
                        "business_name": bad,
                        "issue_type": "kyc_onboarding",
                        "summary": "Need KYC status",
                    },
                    sid,
                )
                self.assertEqual(res.get("missing_field"), "business_name")
                self.assertEqual(jd_ops_store.get_tickets(sid), [])

            ok = tools_registry.dispatch(
                "create_support_ticket",
                {
                    "business_name": "Royal Electronics",
                    "issue_type": "kyc_onboarding",
                    "summary": "Need KYC status",
                },
                sid,
            )
            self.assertIn("ticket_id", ok)
            self.assertEqual(len(jd_ops_store.get_tickets(sid)), 1)
        jd_ops_store.clear_ops(sid)


if __name__ == "__main__":
    unittest.main()
