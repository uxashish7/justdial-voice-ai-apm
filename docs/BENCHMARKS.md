# Justdial Voice AI — Evaluation & Benchmark Report

This report documents the empirical performance, accuracy, unit-economics, caching, and Speech-to-Speech (`Gemini Live`) benchmarks for **Justdial Voice AI Studio**.

- **Pricing Assumption:** `₹85/USD` (`$0.10/1M` input, `$0.40/1M` output for `gemini-3.5-flash-lite`)
- **Dataset:** [`backend/evals/dataset.json`](../backend/evals/dataset.json) — 16 golden cases across 4 persona presets (`msme`, `support`, `genie`, `hinglish`) plus hallucination and Phase-2 PSTN guardrails.
- **Re-run Unified Suite (after daily quota reset or with a billed key):**
  ```bash
  backend/.venv/bin/python -m evals.run_eval --no-judge --live-ws
  ```

---

## 1. Cascaded Pipeline Benchmark (Batch vs. Streaming, RAG vs. RAG-less)

- **Timestamp (UTC):** `2026-12-07 15:33:37 UTC` (`in-process FastAPI TestClient`, `0` API errors across all 48 turns)
- **Model:** `gemini-flash` (`gemini-3.5-flash-lite`), plus `gemini-3.5-flash-lite` LLM-as-judge (`Groundedness` & `Conciseness`, `1–5`)
- **Methodology Note:** This 48-turn run executed before per-mode `_QUERY_CACHE` clearing was added to `run_eval.py`. Consequently, `rag_batch` measured **cold RAG** embedding lookups (`776.42 ms` p50), whereas `rag_stream` ran immediately afterward with a **warm `_QUERY_CACHE`** (`0.46 ms` p50). See Section 2 for an isolated Cold vs. Warm cache benchmark.
  *(A subsequent unified run after adding cache-reset was deferred because `gemini-3.5-flash-lite` hit its 500 RPD free-tier quota.)*

| Mode | Avg Prompt Tok | Est. ₹ / 1k Turns | RAG p50 / p95 (ms) | TTFT p50 / p95 (ms) | Total p50 / p95 (ms) | Write/Math Acc % | False-Write % | Read-Lookup Inv % (RAG-Grounded %) | Fact & Guardrail % | Judge Grounded / Concise |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ragless_batch` | 14622.1 | ₹126.07 | 0.0 / 0.0 (no RAG) | 4378.47 / 16988.17 | 4378.60 / 16988.74 | 100.0% | 9.1% | 60.0% (60.0%) | 100.0% | 4.88 / 5.0 |
| `rag_batch` | 729.5 | ₹7.76 | 776.42 / 1066.04 (cold) | 2927.10 / 19799.07 | 3430.13 / 20487.96 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | 5.0 / 5.0 |
| `rag_stream` | 729.5 | ₹7.71 | 0.46 / 0.82 (warm) | 2798.62 / 8981.49 | 3046.72 / 9155.15 | 100.0% | 0.0% | 40.0% (100.0%) | 100.0% | 4.88 / 4.81 |

> **RAG vs. RAG-less Impact:** **`95.0%` prompt token reduction** (`14,622.1 → 729.5` tokens/turn) and **`93.8%` LLM API cost reduction** (`₹126.07 → ₹7.76` per 1,000 turns), while cutting False-Write Rate from `9.1%` to **`0.0%`**.

### Per-Preset Breakdown (`rag_stream`, `15:33:37 UTC`)

| Preset | Cases | Fact & Guardrail % | Write/Math Acc % | False-Write % | Avg Prompt Tok | p50 Total (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `msme` | 5 | 100.0% | 100.0% | 0.0% | 709.2 | 2942.93 |
| `support` | 4 | 100.0% | 100.0% | 0.0% | 685.5 | 1657.43 |
| `genie` | 4 | 100.0% | 100.0% | 0.0% | 711.8 | 4873.52 |
| `hinglish` | 3 | 100.0% | 100.0% | 0.0% | 845.7 | 2907.46 |

### Tool Reliability Analysis (Write/Math vs. Read-Lookup)

- **Write & Math Tool Accuracy (`100.0%` across all 3 modes):** Every transaction/calculation case (`add_to_cart`, `savings_annual_vs_monthly`, `top_k_expensive`, `create_support_ticket`, `qualify_and_log_lead`) fired reliably in `ragless_batch`, `rag_batch`, and `rag_stream`.
- **False-Write Rate (`0.0%` in RAG vs. `9.1%` in RAG-less):** In `ragless_batch`, `support_instant_kyc_docs` (informational query about accepted KYC documents) erroneously triggered `create_support_ticket`. Focused `top_k=4` RAG context eliminated unnecessary tool misfires (`0.0%` false-write rate across `rag_batch` and `rag_stream`).
- **Read-Lookup Invocation (`40.0%` raw vs. `100.0%` RAG-Grounded):** On `msme_smart_assist_pricing`, `hinglish_sixer_pricing`, and `hinglish_delhi_ac_quotes` (tagged `tool_policy: "optional_with_rag"`), `rag_batch` and `rag_stream` skipped redundant `product_info` / `lookup_verified_quotes` tool calls because FAISS RAG already injected the exact `₹` catalog and dealer quote chunks into context—answering accurately (`100.0%` fact pass) without an extra LLM tool round-trip. Strict quote lookups requiring multi-dealer filtering (`genie_pune_solar`, `genie_mumbai_spine`) invoked `lookup_verified_quotes` `100%` of the time.

---

## 2. Query-Embedding Cache Benchmark (`_QUERY_CACHE` LRU-128)

- **Timestamp (UTC):** `2026-12-07 15:58:30 UTC` (`backend/app/rag/service.py`, 4 representative queries across `msme`, `support`, `genie`, `hinglish`)

| Cache State | Queries | RAG p50 (ms) | RAG p95 (ms) | Notes |
| :--- | ---: | ---: | ---: | :--- |
| **Cold Cache** (after `_QUERY_CACHE.clear()`) | 4 | **899.89** | 1115.19 | Includes live `gemini-embedding-001` API round-trip + FAISS top-4 search |
| **Warm Cache** (`_QUERY_CACHE` LRU-128 hit) | 4 | **0.44** | 0.47 | In-memory NumPy vector reuse + FAISS top-4 search |

> **Cache Speedup:** **`2,045.2×` faster retrieval** (`899.89 ms → 0.44 ms` p50), removing nearly a full second of retrieval latency on repeat caller queries.

---

## 3. Native Speech-to-Speech Benchmark (`Gemini Live` `/ws/live`)

- **Timestamp (UTC):** `2026-12-07 15:58:30 UTC` (`models/gemini-3.8-live`, WebSocket voice `Aoede`, `rag` mode with live tools)
- **Probe Setup:** 4 realistic queries synthesized into spoken audio (`ElevenLabs Monika (Indian)`), decoded to 16 kHz mono Int16 PCM via `ffmpeg`, streamed in 100 ms frames + trailing silence + `audio_end` over `/ws/live`.
- **Errors:** `0 / 4` (`100%` turn completion & audio streaming success)

| Probe | Preset | Input Audio | TTS Source | Input Transcript Heard | TTFA (ms) | Total (ms) | Output Chunks (24 kHz) | Tools Fired | Error |
| :--- | :--- | ---: | :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| `live_genie_solar` | `genie` | 5.02s | `elevenlabs` | Compare verified Pune solar panel dealers under 65,000 rupees per kilowatt. | **418.67** | 14970.56 | 21 | `lookup_verified_quotes` | - |
| `live_hinglish_ac` | `hinglish` | 4.39s | `elevenlabs` | नमस्ते, मुझे दिल्ली एनसीआर में एसी रिपेयर के वेरीफाइड कोट्स चाहिए। | **735.02** | 16455.60 | 28 | `lookup_verified_quotes` | - |
| `live_msme_sixer` | `msme` | 2.93s | `elevenlabs` | What is the monthly and annual price of JD Sixer pack? | **1037.77** | 12153.75 | 20 | `add_to_cart`, `annual_pricing` | - |
| `live_msme_cart` | `msme` | 4.60s | `elevenlabs` | Add JD Sixer Pack growth tier to my cart and calculate annual savings. | **1151.63** | 15803.50 | 26 | `add_to_cart`, `savings_annual_vs_monthly` | - |

> **Gemini Live S2S Summary:** `4/4` spoken PCM probes streamed 24 kHz audio replies cleanly (`0` errors) with **p50 TTFA `886.39 ms`** and **p95 TTFA `1134.55 ms`** (measured from `audio_end` to first output audio frame, including RAG + tool round-trips).

### Cascaded vs. Native S2S Trade-offs (PM Decision Guide)

| Dimension | Cascaded Pipeline (`ASR → RAG + LLM Stream → TTS`) | Native S2S (`Gemini Live` `/ws/live`) |
| :--- | :--- | :--- |
| **Voice Latency (TTFA)** | `~2.8s` LLM TTFT + sentence TTS (`~0.5–1.5s` ElevenLabs/Gemini Flash-Lite TTS) | **Sub-second S2S:** `418.67 ms – 1151.63 ms` TTFA (`886.39 ms` p50) |
| **Hinglish & `₹` Speech Polish** | Deterministic `normalize_for_speech()` converts `₹6,000/mo` → `"छह हज़ार रुपये प्रति माह"` via Indian voices (`Monika`, `Anika`, `Rivan`) | Good Devanagari ASR & natural prosody, but numeric/currency verbalization relies on model speech behavior rather than custom regex normalization |
| **Tool & Cost Predictability** | Tight deterministic prompt control, per-stage telemetry (`ASR / RAG / LLM / Tool / TTS`), low `₹7.71 / 1k turns` LLM cost | Native audio-to-audio turn-taking & seamless barge-in; higher per-minute audio token cost; ideal for real-time consumer voice UX |

---

## 4. Multi-Provider ASR & TTS Latency Benchmark

- **Timestamp (UTC):** `2026-12-08 21:06:36 UTC` (English `en_jd` + Hindi/Hinglish `hi_jd` with `normalize_for_speech()`)

### ASR Latency Comparison

| Provider | Utterance | Language | Latency (ms) | Status | Transcript Preview |
| :--- | :--- | :--- | ---: | :--- | :--- |
| `elevenlabs` | `en_jd` | `en` | 1526.74 | ok | JD Verified Annual Package costs 12,000 rupees per year. |
| `elevenlabs` | `hi_jd` | `hi` | 1248.11 | ok | नमस्ते, मुझे पुणे में तीन kilowatt solar panel का 58,000 रुपय... |
| `deepgram` | `en_jd` | `en` | - | skipped (no key) | - |
| `deepgram` | `hi_jd` | `hi` | - | skipped (no key) | - |
| `openai` | `en_jd` | `en` | - | error | OpenAI ASR error 429: { "error": { "message": "Yo... |
| `openai` | `hi_jd` | `hi` | - | error | OpenAI ASR error 429: { "error": { "message": "Yo... |
| `gemini` | `en_jd` | `en` | 8606.54 | ok | Zedi verified annual package cost 12,000 rupees per year. |
| `gemini` | `hi_jd` | `hi` | 9690.63 | ok | नमस्ते मुझे पुणे में 3 किलोवाट सोलर पैनल का ₹58000 वाला रेट च... |

### TTS Latency Comparison

| Provider | Voice | Utterance | Language | Latency (ms) | Audio Bytes | Status |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- |
| `elevenlabs` | `Anika (Indian)` | `en_jd` | `en` | 490.97 | 62,736 | ok |
| `elevenlabs` | `Anika (Indian)` | `hi_jd` | `hi` | 468.86 | 85,724 | ok |
| `deepgram` | `aura-2-asteria-en` | `en_jd` | `en` | - | - | skipped (no key) |
| `deepgram` | `aura-2-asteria-en` | `hi_jd` | `hi` | - | - | skipped (no key) |
| `cartesia` | `Tessa (Cartesia)` | `en_jd` | `en` | - | - | skipped (no key) |
| `cartesia` | `Tessa (Cartesia)` | `hi_jd` | `hi` | - | - | skipped (no key) |
| `openai` | `nova` | `en_jd` | `en` | - | - | error |
| `openai` | `nova` | `hi_jd` | `hi` | - | - | error |
| `gemini` | `Kore` | `en_jd` | `en` | 4144.17 | 43,820 | ok |
| `gemini` | `Kore` | `hi_jd` | `hi` | 3598.64 | 48,044 | ok |
