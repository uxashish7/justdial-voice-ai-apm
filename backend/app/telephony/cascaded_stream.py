"""Cascaded bidirectional WebSocket relay for Vobiz <Stream>.

Runs the full customizable Cascaded voice workflow directly on Vobiz 16 kHz / 24 kHz
WebSocket audio frames without legacy <Gather> webhooks:
  16 kHz PCM IN -> Energy VAD + Barge-in -> BYO ASR -> FAISS RAG + run_stream() LLM
  + PIN-gated tools -> Sentence-level 24 kHz PCM TTS -> 50 ms playAudio OUT.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from typing import Any, Awaitable, Callable

import numpy as np
from fastapi import WebSocket

from app import audio
from app.asr import service as asr_service
from app.llm.orchestrator import ChatRequest, cancel_last, record_cancelled_turn, run_stream
from app.tools import jd_ops_store
from app.tts import service as tts_service

logger = logging.getLogger(__name__)

_IN_SAMPLE_RATE = 16000
_IN_BYTES_PER_SEC = _IN_SAMPLE_RATE * 2
_OUT_BYTES_PER_SEC = 24000 * 2
_WAIT_CUE_DELAY_SEC = 1.8
_SENTENCE_RE = re.compile(r"[^.!?।]*[.!?।]+(?:\s|$)")
_BARGE_RMS = {"off": 1e9, "low": 1800.0, "medium": 1050.0, "high": 650.0}


def _pcm_rms(pcm: bytes) -> float:
    aligned = len(pcm) - (len(pcm) % 2)
    if aligned < 2:
        return 0.0
    samples = np.frombuffer(pcm[:aligned], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)))


class CascadedStreamSession:
    """Streams Vobiz 16 kHz audio through ASR -> run_stream LLM -> 24 kHz PCM TTS."""

    def __init__(
        self,
        *,
        vobiz_ws: WebSocket,
        stream_id: str,
        canon_sid: str,
        session_id: str,
        ctx: dict[str, Any],
        keys: dict[str, str],
        presets: dict[str, dict[str, Any]],
        phone_rules: str,
        append_log: Callable[[str, dict[str, Any]], None],
        put_meta: Callable[[str, dict[str, Any]], None],
        est_cost_fn: Callable[[str, int, int], float],
        hangup_fn: Callable[[], Awaitable[Any]] | None = None,
        play_chunk_bytes: int = 2400,
    ) -> None:
        self.vobiz_ws = vobiz_ws
        self.stream_id = stream_id
        self.canon_sid = canon_sid
        self.session_id = session_id
        self.ctx = ctx
        self.keys = keys
        self.presets = presets
        self.phone_rules = phone_rules
        self.append_log = append_log
        self.put_meta = put_meta
        self.est_cost_fn = est_cost_fn
        self.hangup_fn = hangup_fn
        self.play_chunk_bytes = play_chunk_bytes

        self._ws_send_lock = asyncio.Lock()
        self._active_turn: asyncio.Task[Any] | None = None
        self._playback_until = 0.0
        self._play_started_at = 0.0
        self._barge_ins = 0
        self._turn_gen = 0
        self._end_requested = False
        self._waiting_cue_cache: dict[tuple[str, str, str], bytes] = {}
        self._cue_lock = asyncio.Lock()

    async def _send_play_audio(
        self,
        pcm_24k: bytes,
        on_first_chunk: Callable[[], None] | None = None,
        turn_gen: int | None = None,
    ) -> int:
        if not pcm_24k or (turn_gen is not None and turn_gen != self._turn_gen):
            return 0
        now = time.perf_counter()
        if not self._play_started_at or now > self._playback_until:
            self._play_started_at = now
        self._playback_until = max(self._playback_until, now) + (len(pcm_24k) / _OUT_BYTES_PER_SEC)
        chunks = 0
        for i in range(0, len(pcm_24k), self.play_chunk_bytes):
            if turn_gen is not None and turn_gen != self._turn_gen:
                break
            chunk_b64 = base64.b64encode(pcm_24k[i : i + self.play_chunk_bytes]).decode("ascii")
            async with self._ws_send_lock:
                if turn_gen is not None and turn_gen != self._turn_gen:
                    break
                await self.vobiz_ws.send_json({
                    "event": "playAudio",
                    "streamId": self.stream_id,
                    "media": {
                        "contentType": "audio/x-l16",
                        "sampleRate": 24000,
                        "payload": chunk_b64,
                    },
                })
            chunks += 1
            if chunks == 1 and on_first_chunk is not None:
                on_first_chunk()
            await asyncio.sleep(0)
        return chunks

    async def _send_clear_audio(self) -> None:
        self._playback_until = 0.0
        self._play_started_at = 0.0
        async with self._ws_send_lock:
            await self.vobiz_ws.send_json({"event": "clearAudio", "streamId": self.stream_id})

    def _is_agent_audible(self) -> bool:
        now = time.perf_counter()
        turn_active = self._active_turn is not None and not self._active_turn.done()
        return turn_active or now < self._playback_until

    def _pick_asr(self) -> tuple[str, str]:
        pref = str(self.ctx.get("asr_provider") or "elevenlabs").strip().lower()
        for p in [pref, "elevenlabs", "deepgram", "openai", "gemini"]:
            if p != "browser" and self.keys.get(p):
                return p, self.keys[p]
        return "", ""

    def _pick_tts(self) -> tuple[str, str]:
        pref = str(self.ctx.get("tts_provider") or "elevenlabs").strip().lower()
        for p in [pref, "elevenlabs", "deepgram", "cartesia", "openai", "gemini"]:
            if self.keys.get(p):
                return p, self.keys[p]
        return "", ""

    async def _synth_and_stream(
        self,
        text: str,
        tts_prov: str,
        voice: str | None,
        tts_key: str,
        lang: str,
        on_first_chunk: Callable[[], None] | None = None,
        turn_gen: int | None = None,
    ) -> tuple[float, int]:
        if turn_gen is not None and turn_gen != self._turn_gen:
            return 0.0, 0
        res = await asyncio.to_thread(
            tts_service.synthesize,
            text,
            provider=tts_prov,
            voice=voice,
            api_key=tts_key,
            language=lang,
            output_format="pcm_24000",
        )
        if turn_gen is not None and turn_gen != self._turn_gen:
            return 0.0, 0
        chunks = await self._send_play_audio(
            res.get("audio") or b"", on_first_chunk=on_first_chunk, turn_gen=turn_gen
        )
        return float(res.get("tts_ms") or 0.0), chunks

    async def _get_waiting_cue_audio(
        self, tts_prov: str, tts_key: str, tts_lang: str, voice: str | None
    ) -> bytes:
        cache_key = (tts_prov, tts_lang, str(voice or ""))
        cached = self._waiting_cue_cache.get(cache_key)
        if cached is not None:
            return cached
        async with self._cue_lock:
            cached = self._waiting_cue_cache.get(cache_key)
            if cached is not None:
                return cached
            phrase = (
                "एक सेकंड, मैं चेक कर रही हूँ।"
                if tts_lang == "hi"
                else "One moment, checking that now."
            )
            try:
                res = await asyncio.to_thread(
                    tts_service.synthesize,
                    phrase,
                    provider=tts_prov,
                    voice=voice,
                    api_key=tts_key,
                    language=tts_lang,
                    output_format="pcm_24000",
                )
                pcm = bytes(res.get("audio") or b"")
            except Exception:
                pcm = b""
            self._waiting_cue_cache[cache_key] = pcm
            return pcm

    def _is_hinglish(self, preset_key: str, asr_lang: str) -> bool:
        prompt = str(self.ctx.get("system_prompt") or "").lower()
        return (
            preset_key == "hinglish"
            or asr_lang.startswith("hi")
            or str(self.ctx.get("lang_style") or "").lower() == "hinglish"
            or "hinglish" in prompt
            or "devanagari" in prompt
        )

    async def _play_greeting(self, preset_key: str, lang: str, voice: str | None) -> None:
        tts_prov, tts_key = self._pick_tts()
        if not tts_prov:
            return
        my_gen = self._turn_gen
        is_hi_mode = self._is_hinglish(preset_key, lang)
        tts_lang = "hi" if is_hi_mode else "en"
        if is_hi_mode:
            greeting = "नमस्ते! Justdial Voice AI में आपका स्वागत है। बताइए, मैं आपकी क्या मदद कर सकती हूँ?"
        else:
            greeting = "Namaste! Welcome to Justdial Voice AI. How can I help you today?"
        try:
            await self._synth_and_stream(greeting, tts_prov, voice, tts_key, tts_lang, turn_gen=my_gen)
        except Exception:
            logger.exception("CascadedStream greeting TTS failed for %s", self.canon_sid)

    async def _run_turn(self, pcm_16k: bytes, vad_wait_ms: float = 0.0, turn_gen: int | None = None) -> None:
        my_gen = self._turn_gen if turn_gen is None else turn_gen
        turn_trace_id = f"tr_{uuid.uuid4().hex[:8]}"
        t0 = time.perf_counter()
        asr_prov, asr_key = self._pick_asr()
        tts_prov, tts_key = self._pick_tts()
        if not asr_prov or not tts_prov:
            self.append_log(self.canon_sid, {
                "ts": round(time.time(), 1),
                "engine": "cascaded_stream",
                "speech": "(voice)",
                "reply": "Missing ASR or TTS API key for Cascaded Stream.",
                "tools": [],
                "verified": jd_ops_store.is_phone_verified(self.session_id),
                "error": "Missing ASR/TTS key.",
            })
            return

        preset_key = str(self.ctx.get("preset") or "msme").lower()
        preset = self.presets.get(preset_key, self.presets["msme"])
        asr_lang = str(self.ctx.get("asr_language") or preset["asr_language"] or "en").strip().lower()
        tts_lang = "hi" if self._is_hinglish(preset_key, asr_lang) else "en"
        voice = str(self.ctx.get("voice") or preset["voice"])

        # 1. ASR (16 kHz mono PCM16 WAV wrapped in memory, bypasses ffmpeg subprocess)
        wav = audio.pcm_to_wav(pcm_16k, sample_rate=16000, channels=1, bits=16)
        try:
            asr_res = await asyncio.to_thread(
                asr_service.transcribe, wav, provider=asr_prov, api_key=asr_key, language=asr_lang
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.append_log(self.canon_sid, {
                "ts": round(time.time(), 1),
                "engine": "cascaded_stream",
                "speech": "(audio)",
                "reply": "",
                "tools": [],
                "verified": jd_ops_store.is_phone_verified(self.session_id),
                "error": f"ASR failed: {e}",
            })
            return

        user_text = (asr_res.get("text") or "").strip()
        asr_ms = round(float(asr_res.get("asr_ms") or 0.0), 2)
        if not user_text:
            return

        # 2. Build ChatRequest for run_stream()
        knowledge = str(self.ctx.get("knowledge") or "rag").lower()
        use_rag = knowledge == "rag"
        use_context = knowledge == "ragless"
        tools_enabled = bool(self.ctx.get("tools_enabled", True))
        custom_tools = self.ctx.get("enabled_tools")
        if not tools_enabled:
            enabled_tools: list[str] | None = []
        elif isinstance(custom_tools, list):
            enabled_tools = list(custom_tools)
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")
        else:
            enabled_tools = list(preset["enabled_tools"])
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")

        base_prompt = (self.ctx.get("system_prompt") or "").strip() or preset["prompt"]
        model_key = str(self.ctx.get("model_key") or "gemini-flash")
        top_k = max(1, min(int(self.ctx.get("top_k") or preset["top_k"]), 3))
        req = ChatRequest(
            session_id=self.session_id,
            message=user_text,
            model_key=model_key,
            mode="stream",
            system_prompt=f"{base_prompt}\n\n{self.phone_rules}",
            response_length=str(self.ctx.get("response_length") or "low"),
            verbatim_turns=10,
            use_context=use_context,
            temperature=float(self.ctx.get("temperature") if self.ctx.get("temperature") is not None else 0.3),
            keys=self.keys,
            tools_enabled=tools_enabled,
            enabled_tools=enabled_tools,
            use_rag=use_rag,
            top_k=top_k,
            rerank=False,
            skip_summary=True,
            trace_id=turn_trace_id,
        )

        # 3. Stream LLM deltas -> split sentences -> stream 24 kHz PCM TTS concurrently
        acc: list[str] = []
        pending = ""
        meta: dict[str, Any] = {}
        lat0: dict[str, Any] = {}
        err_msg: str | None = None
        first_tts_ms = 0.0
        first_sentence_at = 0.0
        first_audio_sent_at = 0.0
        audio_chunks = 0
        stream_completed = False
        cancel_recorded = False

        def _mark_cancelled() -> None:
            nonlocal cancel_recorded
            if cancel_recorded:
                return
            cancel_recorded = True
            if stream_completed:
                cancel_last(self.session_id)
            else:
                record_cancelled_turn(self.session_id, user_text, "".join(acc))

        tts_queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _tts_consumer() -> None:
            nonlocal first_tts_ms, first_audio_sent_at, audio_chunks
            def _mark_first() -> None:
                nonlocal first_audio_sent_at
                if not first_audio_sent_at:
                    first_audio_sent_at = time.perf_counter()

            while True:
                sent = await tts_queue.get()
                if sent is None or my_gen != self._turn_gen:
                    break
                try:
                    t_ms, n_chunks = await self._synth_and_stream(
                        sent, tts_prov, voice, tts_key, tts_lang, on_first_chunk=_mark_first, turn_gen=my_gen
                    )
                    if not first_tts_ms and n_chunks > 0:
                        first_tts_ms = round(t_ms, 2)
                    audio_chunks += n_chunks
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Sentence TTS failed (%s): %s", tts_prov, exc)

        async def _waiting_cue_watcher() -> None:
            try:
                await asyncio.sleep(_WAIT_CUE_DELAY_SEC)
                if not first_audio_sent_at and my_gen == self._turn_gen:
                    cue_pcm = await self._get_waiting_cue_audio(tts_prov, tts_key, tts_lang, voice)
                    if not first_audio_sent_at and my_gen == self._turn_gen and cue_pcm:
                        await self._send_play_audio(cue_pcm, turn_gen=my_gen)
            except asyncio.CancelledError:
                return
            except Exception:
                return

        tts_worker = asyncio.create_task(_tts_consumer())
        cue_worker = asyncio.create_task(_waiting_cue_watcher())
        t_llm_start = time.perf_counter()
        try:
            async for ev in run_stream(req):
                if my_gen != self._turn_gen:
                    break
                et = ev.get("type")
                if et == "delta":
                    delta = ev.get("text") or ""
                    acc.append(delta)
                    pending += delta
                    while True:
                        m = _SENTENCE_RE.match(pending)
                        if not m:
                            break
                        sent = m.group(0).strip()
                        pending = pending[m.end():]
                        if len(sent) > 2:
                            if not first_sentence_at:
                                first_sentence_at = time.perf_counter()
                            await tts_queue.put(sent)
                elif et == "done":
                    stream_completed = True
                    meta = ev.get("meta") or {}
                    lat0 = ev.get("latency") or {}
                elif et == "error":
                    err_msg = ev.get("error") or "LLM stream error"
            tail = pending.strip()
            if tail and not err_msg and my_gen == self._turn_gen:
                if not first_sentence_at:
                    first_sentence_at = time.perf_counter()
                await tts_queue.put(tail)
        except asyncio.CancelledError:
            tts_worker.cancel()
            cue_worker.cancel()
            _mark_cancelled()
            raise
        finally:
            if not cue_worker.done():
                cue_worker.cancel()
            await tts_queue.put(None)
            try:
                await tts_worker
            except asyncio.CancelledError:
                tts_worker.cancel()
                if not cue_worker.done():
                    cue_worker.cancel()
                _mark_cancelled()
                raise

        reply_text = "".join(acc).strip()
        rag_ms = round(float(lat0.get("rag_ms") or 0.0), 2)
        tool_ms = round(float(lat0.get("tool_ms") or 0.0), 2)
        llm_first_ms = round(
            max(0.0, ((first_sentence_at - t_llm_start) * 1000.0) - rag_ms - tool_ms)
            if first_sentence_at
            else float(lat0.get("llm_ttft_ms") or lat0.get("llm_total_ms") or 0.0),
            2,
        )
        buffer_ms = 50.0 if audio_chunks > 0 else 0.0
        measured_sum = asr_ms + rag_ms + llm_first_ms + tool_ms + first_tts_ms + buffer_ms
        raw_ttfa = ((first_audio_sent_at - t0) * 1000.0 + buffer_ms) if first_audio_sent_at else measured_sum
        ttfa_ms = round(max(measured_sum, raw_ttfa), 2)
        other_ms = round(max(0.0, ttfa_ms - measured_sum), 2)
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        prompt_tok = int(meta.get("prompt_tokens") or 0)
        out_tok = max(1, round(len(reply_text) / 4)) if reply_text else 0
        tool_names = [t.get("name", "") for t in (meta.get("tool_calls") or [])]

        self.append_log(self.canon_sid, {
            "ts": round(time.time(), 1),
            "trace_id": turn_trace_id,
            "engine": "cascaded_stream",
            "speech": user_text,
            "reply": reply_text or (f"(error: {err_msg})" if err_msg else ""),
            "tools": tool_names,
            "verified": jd_ops_store.is_phone_verified(self.session_id),
            "error": err_msg,
            "latency": {
                "asr_ms": asr_ms,
                "rag_ms": rag_ms,
                "llm_ms": llm_first_ms,
                "tool_ms": tool_ms,
                "tts_ms": first_tts_ms,
                "buffer_ms": buffer_ms,
                "other_ms": other_ms,
                "endpoint_ms": round(vad_wait_ms, 1),
                "ttfa_ms": ttfa_ms,
                "total_ms": total_ms,
                "audio_chunks": audio_chunks,
                "barge_ins": self._barge_ins,
            },
            "meta": {
                "model_key": model_key,
                "asr_provider": asr_prov,
                "tts_provider": tts_prov,
                "voice": voice,
                "prompt_tokens": prompt_tok,
                "out_tokens": out_tok,
                "cost_inr_per_1k": self.est_cost_fn(model_key, prompt_tok, out_tok),
            },
        })

        if "end_call" in tool_names and my_gen == self._turn_gen:
            if audio_chunks > 0:
                wait_sec = max(0.0, self._playback_until - time.perf_counter()) + 0.35
                if wait_sec > 0:
                    await asyncio.sleep(min(wait_sec, 8.0))
            if self.hangup_fn is not None:
                try:
                    await self.hangup_fn()
                except Exception:
                    logger.exception("CascadedStream hangup_fn failed for %s", self.canon_sid)
            else:
                self.put_meta(self.canon_sid, {"ended": True})
            self._end_requested = True

    async def _cancel_active_turn(self) -> None:
        self._turn_gen += 1
        if self._active_turn and not self._active_turn.done():
            self._active_turn.cancel()
            try:
                await self._active_turn
            except (asyncio.CancelledError, Exception):
                pass
        self._active_turn = None

    async def run(self) -> None:
        preset_key = str(self.ctx.get("preset") or "msme").lower()
        preset = self.presets.get(preset_key, self.presets["msme"])
        asr_lang = str(self.ctx.get("asr_language") or preset["asr_language"] or "en").strip().lower()
        voice = str(self.ctx.get("voice") or preset["voice"])
        endpoint_sec = max(0.25, min(float(self.ctx.get("endpoint_ms") or 550) / 1000.0, 2.0))
        barge_mode = str(self.ctx.get("barge_in") or "medium").strip().lower()
        barge_thresh = _BARGE_RMS.get(barge_mode, _BARGE_RMS["medium"])

        asr_prov, _ = self._pick_asr()
        tts_prov, _ = self._pick_tts()
        self.put_meta(self.canon_sid, {
            "engine": "cascaded_stream",
            "preset": preset_key,
            "model_key": str(self.ctx.get("model_key") or "gemini-flash"),
            "asr_provider": asr_prov or "missing",
            "tts_provider": tts_prov or "missing",
            "voice": voice,
            "knowledge": str(self.ctx.get("knowledge") or "rag"),
            "tools_enabled": bool(self.ctx.get("tools_enabled", True)),
        })

        self._active_turn = asyncio.create_task(self._play_greeting(preset_key, asr_lang, voice))
        cue_warmup = (
            asyncio.create_task(
                self._get_waiting_cue_audio(
                    tts_prov, self._pick_tts()[1], "hi" if self._is_hinglish(preset_key, asr_lang) else "en", voice
                )
            )
            if tts_prov
            else None
        )

        noise_samples: list[float] = []
        noise_floor = 120.0
        speech_thresh = 420.0
        recording = False
        pre_roll: list[bytes] = []
        utt_buf = bytearray()
        speech_frames = 0
        barge_frames = 0
        last_voice_ts = 0.0

        def _launch_utterance() -> None:
            nonlocal recording, speech_frames
            recording = False
            speech_frames = 0
            vad_wait = max(0.0, (time.perf_counter() - last_voice_ts) * 1000.0) if last_voice_ts else 0.0
            pcm = bytes(utt_buf)
            utt_buf.clear()
            # Minimum 300 ms utterance avoids triggering ASR on micro-acknowledgements
            if len(pcm) >= int(_IN_BYTES_PER_SEC * 0.30):
                self._turn_gen += 1
                my_gen = self._turn_gen
                self._active_turn = asyncio.create_task(
                    self._run_turn(pcm, vad_wait_ms=vad_wait, turn_gen=my_gen)
                )

        try:
            while not self._end_requested:
                try:
                    msg_ws = await asyncio.wait_for(self.vobiz_ws.receive(), timeout=0.1)
                except asyncio.TimeoutError:
                    if self._end_requested:
                        break
                    if recording and (time.perf_counter() - last_voice_ts) >= endpoint_sec:
                        _launch_utterance()
                    continue

                if msg_ws.get("type") == "websocket.disconnect":
                    break
                if self._end_requested:
                    break
                txt = msg_ws.get("text")
                if not txt:
                    continue
                try:
                    ev = json.loads(txt)
                except (json.JSONDecodeError, TypeError):
                    continue
                ev_type = ev.get("event")
                if ev_type == "stop":
                    if recording and len(utt_buf) >= int(_IN_BYTES_PER_SEC * 0.30):
                        _launch_utterance()
                    break
                if ev_type != "media":
                    continue

                payload = (ev.get("media") or {}).get("payload") or ""
                if not payload:
                    continue
                try:
                    raw_pcm = base64.b64decode(payload)
                except Exception:
                    continue
                if not raw_pcm:
                    continue

                level = _pcm_rms(raw_pcm)
                now = time.perf_counter()

                if len(noise_samples) < 12 and not recording:
                    noise_samples.append(level)
                    noise_floor = min(350.0, sum(noise_samples) / len(noise_samples))
                    speech_thresh = max(380.0, noise_floor * 2.5 + 140.0)

                if self._is_agent_audible():
                    in_grace = (now - self._play_started_at) < 0.35 if self._play_started_at else False
                    if barge_mode != "off" and not in_grace and level > barge_thresh:
                        barge_frames += 1
                        if barge_frames >= 4:
                            barge_frames = 0
                            self._barge_ins += 1
                            await self._cancel_active_turn()
                            await self._send_clear_audio()
                            recording = True
                            utt_buf.clear()
                            utt_buf.extend(b"".join(pre_roll[-2:]))
                            utt_buf.extend(raw_pcm)
                            last_voice_ts = now
                    else:
                        barge_frames = max(0, barge_frames - 1)
                    pre_roll = (pre_roll + [raw_pcm])[-2:]
                    continue

                if not recording:
                    pre_roll = (pre_roll + [raw_pcm])[-2:]
                    if level > speech_thresh:
                        speech_frames += 1
                        if speech_frames >= 2:
                            recording = True
                            speech_frames = 0
                            utt_buf.clear()
                            utt_buf.extend(b"".join(pre_roll))
                            last_voice_ts = now
                    else:
                        speech_frames = max(0, speech_frames - 1)
                else:
                    utt_buf.extend(raw_pcm)
                    if level > speech_thresh:
                        last_voice_ts = now
                    elif (now - last_voice_ts) >= endpoint_sec:
                        _launch_utterance()
        finally:
            if cue_warmup and not cue_warmup.done():
                cue_warmup.cancel()
            if self._active_turn and not self._active_turn.done():
                try:
                    await asyncio.wait_for(self._active_turn, timeout=2.0)
                except Exception:
                    await self._cancel_active_turn()
