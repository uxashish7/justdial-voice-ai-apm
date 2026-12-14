# Justdial Voice AI — Evaluation & Benchmark Report

- **Timestamp (UTC):** 2026-12-14 10:22:34 UTC
- **Target:** `in-process FastAPI TestClient` (`live`)
- **Model:** `gemini-flash` (`gemini-3.5-flash-lite`)
- **Cases Evaluated:** 18 (across `msme`, `support`, `genie`, `hinglish` + guardrails)
- **Pricing Assumption:** `₹85/USD` (modeled `₹85/USD` benchmark rates; actual Gemini 3.5 Flash Lite billing varies by tier)
- **Cache Isolation:** `_QUERY_CACHE` cleared before each RAG mode for apples-to-apples cold RAG latency.

## 1. Mode Summary Comparison

| Mode | Avg Prompt Tok | Est. ₹ / 1k Turns | Cold RAG p50 / p95 (ms) | TTFT p50 / p95 (ms) | Total p50 / p95 (ms) | Write/Math Acc % | False-Write % | Read-Lookup Inv % (RAG-Grounded %) | Fact & Guardrail % | Judge Grounded / Concise |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ragless_batch` | 14675.0 | ₹126.30 | 0.0 / 0.0 | 2660.82 / 17281.18 | 2660.88 / 17282.67 | 100.0% | 0.0% | 60.0% (60.0%) | 100.0% | n/a |
| `rag_batch` | 767.7 | ₹8.11 | 783.08 / 1185.57 | 1727.3 / 4851.73 | 2472.05 / 5968.66 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | n/a |
| `rag_stream` | 767.7 | ₹8.12 | 845.96 / 1293.63 | 1745.64 / 2837.78 | 2594.31 / 4124.86 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | n/a |

> **RAG vs. RAG-less Savings:** `94.8%` prompt token reduction (14675.0 → 767.7 tok) and `93.6%` LLM API cost reduction (₹126.30 → ₹8.11 per 1k turns).

> **Warm-Cache Speedup (`_QUERY_CACHE` LRU-128, 4 queries):** Cold RAG p50 `730.7 ms` → Warm Cache RAG p50 `0.29 ms` (`2519.7x` faster, `100.0%` retrieval latency reduction).

## 2. Per-Preset Breakdown (`rag_stream` / Primary Mode)

| Preset | Cases | Fact Pass % | Write/Math Acc % | False-Write % | Avg Prompt Tok | p50 Total (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `msme` | 6 | 100.0% | 100.0% | 0.0% | 715.8 | 2897.14 |
| `support` | 5 | 100.0% | 100.0% | 0.0% | 744.8 | 2000.45 |
| `genie` | 4 | 100.0% | 100.0% | 0.0% | 784.8 | 3220.62 |
| `hinglish` | 3 | 100.0% | 100.0% | 0.0% | 886.7 | 2564.21 |

## 3. Gemini Live Speech-to-Speech (`/ws/live`) Spoken PCM Probes

| Probe | Preset | Input Audio | TTS Source | Input Transcript Heard | TTFA (ms) | Total (ms) | Output Chunks | Tools Fired | Error |
| :--- | :--- | ---: | :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| `live_msme_sixer` | `msme` | 2.9s | `elevenlabs` | What is the monthly and annual price of JD Sixer pack? | 5063.81 | 17958.6 | 24 | add_to_cart, annual_pricing | - |
| `live_msme_cart` | `msme` | 4.47s | `elevenlabs` | Add JD Sixer pack growth tier to my cart and calcula... | 1678.18 | 17137.4 | 29 | add_to_cart, savings_annual_vs_monthly | - |
| `live_genie_solar` | `genie` | 4.7s | `elevenlabs` | Compare verified Pune solar panel dealers under ₹65,... | 1007.0 | 10806.13 | 14 | lookup_verified_quotes | - |
| `live_hinglish_ac` | `hinglish` | 3.63s | `elevenlabs` | नमस्ते, मुझे दिल्ली एनसीआर में एसी रिपेयर के वेरीफाइ... | 824.74 | 15681.7 | 29 | lookup_verified_quotes | - |

> **Gemini Live S2S Summary:** `4/4` probes streamed spoken audio back (`0` errors), p50 TTFA `1342.59 ms`, p95 TTFA `4555.97 ms` (measured from `audio_end` to first 24 kHz audio chunk).

## 4. Multi-Provider ASR & TTS Latency Benchmark

- **Timestamp (UTC):** `2026-12-14 10:22:34 UTC` (English `en_jd` + Hindi/Hinglish `hi_jd` with `normalize_for_speech()`)

### ASR Latency Comparison

| Provider | Utterance | Language | Latency (ms) | Status | Transcript Preview |
| :--- | :--- | :--- | ---: | :--- | :--- |
| `elevenlabs` | `en_jd` | `en` | 1031.11 | ok | JD Verified annual package costs 12,000 rupees per year. |
| `elevenlabs` | `hi_jd` | `hi` | 936.49 | ok | नमस्ते, मुझे पुणे में तीन kilowatt solar panel का 58,000 रुपय... |
| `deepgram` | `en_jd` | `en` | 2082.83 | ok | JD verified annual package cost 12,000 rupees per year. |
| `deepgram` | `hi_jd` | `hi` | 1071.37 | ok | नमस्ते, मुझे पुणे में तीन किलो watt solar panel का अट्ठावन हज... |
| `gemini` | `en_jd` | `en` | 2269.62 | ok | ZD verified annual package costs ₹12,000 per year. |
| `gemini` | `hi_jd` | `hi` | 2198.09 | ok | नमस्ते मुझे पुणे में 3 kW सोलर पैनल का ₹58,000 वाला रेट चाहिए। |

### TTS Latency Comparison (`mp3` output)

| Provider | Voice | Utterance | Language | Latency (ms) | Audio Bytes | Status |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- |
| `elevenlabs` | `Anika (Indian)` | `en_jd` | `en` | 492.75 | 63,572 | ok |
| `elevenlabs` | `Anika (Indian)` | `hi_jd` | `hi` | 1245.25 | 87,814 | ok |
| `deepgram` | `aura-2-asteria-en` | `en_jd` | `en` | 2938.70 | 24,768 | ok |
| `deepgram` | `aura-2-asteria-en` | `hi_jd` | `hi` | 3229.00 | 38,736 | ok |
| `cartesia` | `Tessa (Cartesia)` | `en_jd` | `en` | 740.55 | 56,469 | ok |
| `cartesia` | `Tessa (Cartesia)` | `hi_jd` | `hi` | 943.81 | 115,819 | ok |
| `gemini` | `Kore` | `en_jd` | `en` | 2988.72 | 36,716 | ok |
| `gemini` | `Kore` | `hi_jd` | `hi` | 3668.74 | 46,892 | ok |

> **Skipped / Unmet-Quota Providers:** ASR `openai` (`en_jd`): OpenAI ASR error 429: { "error": { "message": "You have no credits remaining. Add ...; ASR `openai` (`hi_jd`): OpenAI ASR error 429: { "error": { "message": "You have no credits remaining. Add ...; TTS `openai` (`en_jd`): OpenAI TTS error 429: { "error": { "message": "You have no credits remaining. Add ...; TTS `openai` (`hi_jd`): OpenAI TTS error 429: { "error": { "message": "You have no credits remaining. Add ...

## 5. Vobiz `+91` Phone Hotline Architecture & Telemetry

- **Workbench UI:** `playground/hotline.html` (+91 Indian DID `+918064264631` via Vobiz)
- **Live Key Isolation:** Inbound calls resolve `INBOUND_*_API_KEY` (falling back to public env keys only when unset), keeping public web routes Strict BYO-Key (`GET /health` `keys_env` stays `false`).

| Engine Mode | Audio Transport | ASR -> LLM -> TTS Workflow | Barge-In & Auth Gate | Telemetry Slices |
| :--- | :--- | :--- | :--- | :--- |
| **`cascaded_stream`** | Vobiz `<Stream>` WebSocket (`16 kHz` PCM in / `24 kHz` PCM out) | Server RMS VAD (`550 ms` endpoint) -> Zero-`ffmpeg` PCM WAV (`audio.is_pcm16_wav()`) -> BYO ASR (`Deepgram nova-3` `language=multi` / `ElevenLabs`) -> FAISS RAG + `run_stream()` -> Native `24 kHz` PCM sentence TTS | Sustained RMS `clearAudio` interrupt + `verify_caller_pin` (`PHONE_DEMO_PIN`, Hindi/English spoken PIN parser) | 7-slice Chunk-1 TTFA: `ASR`, `RAG`, `LLM`, `Tools`, `TTS`, `Stream Buf` (`50 ms`), `Other/net` + `endpoint_ms` |
| **`stream`** | Vobiz `<Stream>` WebSocket (`16 kHz` PCM in / `24 kHz` PCM out) | Native Gemini Live S2S (`models/gemini-3.8-live`) audio-to-audio + live FAISS RAG & tool dispatch | Gemini `interrupted` -> `clearAudio` + `verify_caller_pin` gate | `Gemini S2S`, `Tools`, `Stream Buf` (`50 ms`), `Other/net` |
| **`gather`** *(fallback)* | HTTP Webhooks (`/telephony/answer` -> `/telephony/gather` -> `/telephony/poll`) | Carrier `<Gather>` STT (`en-IN` / `hi-IN` / regional) -> `run_batch()` -> MP3 `<Play>` | Carrier `<Gather>` interrupt + `verify_caller_pin` gate | `RAG`, `LLM`, `Tools`, `TTS` |

### Observed Live Call A/B Telemetry (`+91` Cellular Audio)

| Engine Stack | Turns · Tools | TTFA p50 (ms) | TTFA p95 (ms) | Component Timing Notes |
| :--- | :---: | ---: | ---: | :--- |
| **Live S2S (`Gemini 3.8 Live`)** | 10 · 3 | 1,519 | 4,483 | `1,473 ms` last turn; single bidirectional audio WebSocket |
| **Cascaded Stream (`ElevenLabs + Gemini`)** | 6 · 2 | 5,513 | 14,700 | `ASR 588 ms`, `TTS 192 ms` (captured prior to `b041639` `skip_summary=True`) |
| **Cascaded Stream (`Deepgram + Gemini`)** | 5 · 2 | 6,222 | 10,501 | `ASR 943 ms`, `TTS 141 ms` (captured prior to `b041639` `skip_summary=True`) |

## 6. Observed Failures & Notes

- **`ragless_batch` / `msme_smart_assist_pricing`**: tool mismatch (expected ['product_info'], got [])
- **`ragless_batch` / `hinglish_sixer_pricing`**: tool mismatch (expected ['product_info'], got [])

**Read-Lookup Notes (`optional_with_rag`):**
- `rag_batch` / `msme_smart_assist_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_batch` / `hinglish_sixer_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_batch` / `hinglish_delhi_ac_quotes`: answered accurately from retrieved RAG chunks without an extra `lookup_verified_quotes` round-trip.
- `rag_stream` / `msme_smart_assist_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_stream` / `hinglish_sixer_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_stream` / `hinglish_delhi_ac_quotes`: answered accurately from retrieved RAG chunks without an extra `lookup_verified_quotes` round-trip.

## 7. Multi-Turn State & Recovery

- **Timestamp (UTC):** `2026-12-14 10:20:38 UTC` (`live` · `gemini-flash`)

| Scenario | Preset | Turns | State & Recovery Verified | p50 Turn (ms) | Status |
| :--- | :--- | ---: | :--- | ---: | :--- |
| `mt_draft_invalidation` | `msme` | 3 | Draft Invalidation & Fresh Checkout Commit (add_to_cart,prepare_checkout -> remove_item,add_to_cart,prepare_checkout -> checkout) | 2887.66 | PASS |
| `mt_lead_name_recovery` | `genie` | 2 | Placeholder Lead Rejection & Name Recovery (qualify_and_log_lead -> qualify_and_log_lead) | 3538.22 | PASS |
| `mt_tel_pin_recovery` | `msme` | 2 | Phone Session Wrong-PIN Block & Hindi Spoken PIN Recovery (verify_caller_pin -> verify_caller_pin,add_to_cart) | 3584.68 | PASS |
| `mt_barge_in_context` | `msme` | 2 | Barge-In Cancellation Annotation & Clean Context Switch (text -> text) | 2084.61 | PASS |

> **Multi-Turn Summary:** `4/4` state-correction & recovery scenarios passed (overall turn p50 `3165.97 ms`).
