# Justdial Voice AI — Evaluation & Benchmark Report

- **Timestamp (UTC):** 2026-12-09 11:16:54 UTC
- **Target:** `in-process FastAPI TestClient` (`live`)
- **Model:** `gemini-flash` (`gemini-3.5-flash-lite`)
- **Cases Evaluated:** 16 (across `msme`, `support`, `genie`, `hinglish` + guardrails)
- **Pricing Assumption:** `₹85/USD` (modeled `₹85/USD` benchmark rates; actual Gemini 3.5 Flash Lite billing varies by tier)
- **Cache Isolation:** `_QUERY_CACHE` cleared before each RAG mode for apples-to-apples cold RAG latency.

## 1. Mode Summary Comparison

| Mode | Avg Prompt Tok | Est. ₹ / 1k Turns | Cold RAG p50 / p95 (ms) | TTFT p50 / p95 (ms) | Total p50 / p95 (ms) | Write/Math Acc % | False-Write % | Read-Lookup Inv % (RAG-Grounded %) | Fact & Guardrail % | Judge Grounded / Concise |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ragless_batch` | 14622.1 | ₹125.95 | 0.0 / 0.0 | 2615.34 / 3794.99 | 2616.78 / 3795.07 | 100.0% | 18.2% | 60.0% (60.0%) | 100.0% | n/a |
| `rag_batch` | 729.5 | ₹7.90 | 800.92 / 1117.9 | 2136.22 / 4179.79 | 2699.32 / 4692.96 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | n/a |
| `rag_stream` | 727.6 | ₹7.80 | 846.1 / 1086.53 | 1558.63 / 5386.54 | 2673.93 / 6408.17 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | n/a |

> **RAG vs. RAG-less Savings:** `95.0%` prompt token reduction (14622.1 → 729.5 tok) and `93.7%` LLM API cost reduction (₹125.95 → ₹7.90 per 1k turns).

> **Warm-Cache Speedup (`_QUERY_CACHE` LRU-128, 4 queries):** Cold RAG p50 `813.7 ms` → Warm Cache RAG p50 `0.41 ms` (`1984.6x` faster, `99.9%` retrieval latency reduction).

## 2. Per-Preset Breakdown (`rag_stream` / Primary Mode)

| Preset | Cases | Fact Pass % | Write/Math Acc % | False-Write % | Avg Prompt Tok | p50 Total (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `msme` | 5 | 100.0% | 100.0% | 0.0% | 709.2 | 2483.93 |
| `support` | 4 | 100.0% | 100.0% | 0.0% | 685.5 | 2485.69 |
| `genie` | 4 | 100.0% | 100.0% | 0.0% | 711.8 | 3190.18 |
| `hinglish` | 3 | 100.0% | 100.0% | 0.0% | 835.7 | 2214.52 |

## 3. Gemini Live Speech-to-Speech (`/ws/live`) Spoken PCM Probes

| Probe | Preset | Input Audio | TTS Source | Input Transcript Heard | TTFA (ms) | Total (ms) | Output Chunks | Tools Fired | Error |
| :--- | :--- | ---: | :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| `live_msme_sixer` | `msme` | 3.03s | `elevenlabs` | What is the monthly and annual price of JD Six-a-Pack? | 1225.0 | 12447.46 | 21 | product_info | - |
| `live_msme_cart` | `msme` | 4.18s | `elevenlabs` | Add JD Six-Pack Growth Tier to my cart and calculate... | 1365.28 | 13644.88 | 23 | add_to_cart, savings_annual_vs_monthly | - |
| `live_genie_solar` | `genie` | 5.12s | `elevenlabs` | Compare verified Pune solar panel dealers under ₹65,... | 1013.01 | 18654.49 | 33 | lookup_verified_quotes | - |
| `live_hinglish_ac` | `hinglish` | 4.0s | `elevenlabs` | नमस्ते, मुझे दिल्ली एनसीआर में एसी रिपेयर के वेरिफाइ... | 3072.92 | 17656.1 | 28 | lookup_verified_quotes | - |

> **Gemini Live S2S Summary:** `4/4` probes streamed spoken audio back (`0` errors), p50 TTFA `1295.14 ms`, p95 TTFA `2816.77 ms` (measured from `audio_end` to first 24 kHz audio chunk).

## 4. Multi-Provider ASR & TTS Latency Benchmark

- **Timestamp (UTC):** `2026-12-09 11:16:54 UTC` (English `en_jd` + Hindi/Hinglish `hi_jd` with `normalize_for_speech()`)

### ASR Latency Comparison

| Provider | Utterance | Language | Latency (ms) | Status | Transcript Preview |
| :--- | :--- | :--- | ---: | :--- | :--- |
| `elevenlabs` | `en_jd` | `en` | 1418.60 | ok | JD Verified annual package costs 12,000 rupees per year. |
| `elevenlabs` | `hi_jd` | `hi` | 1431.87 | ok | नमस्ते, मुझे पुणे में तीन kilowatt solar panel का 58,000 रुपय... |
| `deepgram` | `en_jd` | `en` | 1945.37 | ok | JD verified annual package cost 12,000 rupees per year. |
| `deepgram` | `hi_jd` | `hi` | 847.03 | ok | नमस्ते, मुझे पुणे में तीन किलो watt solar panel का अट्ठावन हज... |
| `gemini` | `en_jd` | `en` | 1836.60 | ok | JD verified annual package cost 12,000 rupees per year. |
| `gemini` | `hi_jd` | `hi` | 2353.01 | ok | नमस्ते, मुझे पुणे में 3 kW सोलर पैनल का 58,000 रुपए वाला रेट ... |

### TTS Latency Comparison (`mp3` output)

| Provider | Voice | Utterance | Language | Latency (ms) | Audio Bytes | Status |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- |
| `elevenlabs` | `Anika (Indian)` | `en_jd` | `en` | 617.94 | 66,498 | ok |
| `elevenlabs` | `Anika (Indian)` | `hi_jd` | `hi` | 379.85 | 86,560 | ok |
| `deepgram` | `aura-2-asteria-en` | `en_jd` | `en` | 2865.09 | 24,624 | ok |
| `deepgram` | `aura-2-asteria-en` | `hi_jd` | `hi` | 4602.52 | 56,304 | ok |
| `cartesia` | `Tessa (Cartesia)` | `en_jd` | `en` | 698.21 | 59,395 | ok |
| `cartesia` | `Tessa (Cartesia)` | `hi_jd` | `hi` | 778.27 | 98,683 | ok |
| `gemini` | `Kore` | `en_jd` | `en` | 4793.68 | 43,820 | ok |
| `gemini` | `Kore` | `hi_jd` | `hi` | 2930.20 | 47,852 | ok |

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
- **`ragless_batch` / `support_3phase_roadmap`**: false write tool invoked: ['create_support_ticket']
- **`ragless_batch` / `support_instant_kyc_docs`**: false write tool invoked: ['create_support_ticket']
- **`ragless_batch` / `hinglish_sixer_pricing`**: tool mismatch (expected ['product_info'], got [])

**Read-Lookup Notes (`optional_with_rag`):**
- `rag_batch` / `msme_smart_assist_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_batch` / `hinglish_sixer_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_batch` / `hinglish_delhi_ac_quotes`: answered accurately from retrieved RAG chunks without an extra `lookup_verified_quotes` round-trip.
- `rag_stream` / `msme_smart_assist_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_stream` / `hinglish_sixer_pricing`: answered accurately from retrieved RAG chunks without an extra `product_info` round-trip.
- `rag_stream` / `hinglish_delhi_ac_quotes`: answered accurately from retrieved RAG chunks without an extra `lookup_verified_quotes` round-trip.

## 7. Multi-Turn State & Recovery

- **Timestamp (UTC):** `2026-12-14 07:59:40 UTC` (`live` · `gemini-flash`)

| Scenario | Preset | Turns | State & Recovery Verified | p50 Turn (ms) | Status |
| :--- | :--- | ---: | :--- | ---: | :--- |
| `mt_draft_invalidation` | `msme` | 3 | Draft Invalidation & Fresh Checkout Commit (add_to_cart,prepare_checkout -> remove_item,add_to_cart,prepare_checkout -> checkout) | 4968.52 | PASS |
| `mt_lead_name_recovery` | `genie` | 2 | Placeholder Lead Rejection & Name Recovery (qualify_and_log_lead -> qualify_and_log_lead) | 3347.9 | PASS |
| `mt_tel_pin_recovery` | `msme` | 2 | Phone Session Wrong-PIN Block & Hindi Spoken PIN Recovery (verify_caller_pin -> verify_caller_pin,add_to_cart) | 4496.39 | PASS |
| `mt_barge_in_context` | `msme` | 2 | Barge-In Cancellation Annotation & Clean Context Switch (text -> text) | 2822.38 | PASS |

> **Multi-Turn Summary:** `4/4` state-correction & recovery scenarios passed (overall turn p50 `4327.39 ms`).
