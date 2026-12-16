# Justdial Voice AI Hub & Voice LLM PM Workbench

An end-to-end, configurable **Voice AI agent & PM experimentation workbench** built for **Justdial** (Just Dial Limited) — pairing a Justdial MSME & Voice AI storefront with an embedded conversational voice/text widget, an interactive LLM/RAG/Voice benchmarking playground, and a FastAPI orchestration backend.

## Live Deployment & Case Study

- **Frontend (Vercel):** <https://justdial-voice-apm.vercel.app>
- **Playground (Workbench):** <https://justdial-voice-apm.vercel.app/playground/playground.html>
- **Live Voice Agent:** <https://justdial-voice-apm.vercel.app/playground/voice.html>
- **Phone Hotline (`+91` Vobiz):** <https://justdial-voice-apm.vercel.app/playground/hotline.html>
- **2D RAG Explorer:** <https://justdial-voice-apm.vercel.app/playground/rag.html>
- **Backend API (Railway):** <https://justdial-voice-api-production.up.railway.app>
- **PM Case Study:** *Link to Case Study*

> **Reviewer Quick-Start (BYO-Key):** Open **API Keys / ⚙ Settings** in the top bar (or inside the bottom-right **"Ask Justdial Voice AI"** widget) to paste your Gemini key and optional ElevenLabs, Deepgram, or Cartesia keys (or switch web ASR/TTS to `browser` / `gemini`). Dedicated `INBOUND_*_API_KEY` variables isolate `+91` inbound phone calls from public web routes.

## 3-Layer Architecture

1. **Storefront + Embedded Voice Widget (justdial-voice-hub/):**
   - Reskinned Justdial Business & Voice AI Hub (`index.html`, `products.html`, `product.html`, `pricing.html`, `support.html`, `about.html`) driven by `data/catalog.json` (18 Justdial MSME & Voice AI packages across 5 categories, in INR `₹`).
   - Support page CTA (`support.html`) and embedded **"Ask Justdial Voice AI"** widget (`assets/widget.js`) supporting text + live mic VAD endpointing, barge-in interruption, starter prompts, and real-time sync with the site's shopping cart (`assets/cart.js`).
2. **Voice LLM PM Workbench (playground/, symlinked at justdial-voice-hub/playground):**
   - **Playground (playground.html):** Batch vs. Streaming comparison, **3 Justdial Journeys** (*Merchant Growth*, *Merchant Activation & Support*, *Consumer Discovery*) + **`English | Hinglish` switch**, Journey-scoped **Quick SKU/Service Launcher**, RAG vs. RAG-less vs. None toggle, top-k & rerank controls, collapsed Prompt/Tool accordions, context/token inspector, ₹ unit-economics telemetry (**Selected SKU MRR**, **% of MRR**, **Session Total ₹**, and **Cost / Completed Outcome**), live Leads & Tickets CRM/Support panel, and per-stage latency bars.
   - **Live Voice (voice.html):** 3 Justdial Journeys + `English | Hinglish` switch, Cascaded mic → VAD → ASR → LLM → TTS loop with `turnGen` audio fencing, echo-aware barge-in, automatic `end_call` mic shutdown after goodbye playback, Gemini Live Speech-to-Speech (`/ws/live`), and per-stage Time-to-First-Audio (TTFA) pie chart.
   - **Phone Hotline (hotline.html):** Dedicated Vobiz India `+91` telephony console with 3 Journeys + `English | Hinglish` switch, per-call switching between **Live S2S (Gemini Live)** and **Cascaded Stream** (zero-transcode `24 kHz` PCM `<Stream>` WebSocket + `<Gather>` webhook fallback), automatic `end_call` hangup (`DELETE /Call/{id}` + `<Hangup/>`), Engine A/B p50 TTFA comparison, 7-slice TTFA pie chart, inbound profile override, PII-masked JSON call trace export, **Cost / Completed Outcome** (LLM + ₹0.45/min telecom), and `verify_caller_pin` auth gate.
   - **RAG Explorer (rag.html):** Interactive 2D PCA + KMeans cluster scatter plot over `215` indexed chunks with live query projection, retrieved-chunk connectors, shared `API keys` modal, and a Journey-scoped **Quick Launcher** (`GET /evals/matrix`).
3. **FastAPI Backend (backend/):**
   - **LLM Orchestrator (app/llm/):** Supports Gemini (`gemini-3.5-flash-lite`, `gemini-3.1-pro-preview`) and OpenAI (`gpt-4o-mini`, `gpt-4o`) with verbatim + summarized conversation memory, cancelled phone turn preservation (`record_cancelled_turn`), prompt-injection untrusted-data boundary rules, per-turn `trace_id` correlation, and native tool calling.
   - **Tool Registry (app/tools/):** **17** deterministic tools with strict argument/bounds validation, **Draft → Confirm checkout** (`prepare_checkout` → `checkout(draft_id)`), idempotent leads/tickets/orders (`JD-` / `JD-DRF-` / `JD-LD-` / `JD-TKT-` IDs), verified JD Genie quote lookup, PIN-gated phone authorization (`verify_caller_pin` with Hindi/English spoken PIN parsing), and clean session/call termination (`end_call`).
   - **RAG Pipeline (app/rag/):** Prebuilt FAISS `IndexFlatIP` over `215` chunks (`3072`-d `gemini-embedding-2` by default, with `light` OpenAI and `rich` local MiniLM profiles also supported) + LLM/cross-encoder reranking.
   - **Speech (app/asr/, app/tts/, app/audio.py):** Swappable ASR & TTS across **Deepgram** (`nova-3` `language=multi` / `aura-2`), **Cartesia** (`sonic-3` TTS), **ElevenLabs** (`scribe_v1` / `eleven_flash_v2_5`, default voice `Monika (Indian)`), **Gemini** (`gemini-3.5-flash-lite` / `gemini-3.8-flash-lite-tts`), **OpenAI**, and **Browser Web Speech API** — with native `pcm_24000` streaming output and zero-`ffmpeg` `is_pcm16_wav()` bypass.
   - **Telephony (app/telephony/):** Vobiz India REST outbound dialing, `/telephony/answer` XML routing, `VobizStreamRelay` (`Gemini Live` `/ws/vobiz`), and `CascadedStreamSession` (server RMS VAD + `turnGen` fencing + `clearAudio` barge-in + 1.8s waiting cue + sentence-streaming TTS + `trace_id`).

## Evaluation, Benchmarks & Tests

- **Benchmark Report:** [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) — 18-case RAG vs. RAG-less + adversarial eval (`evals/run_eval.py`), `backend/evals/multiturn_cases.json` (`4` multi-turn state-recovery scenarios), `_QUERY_CACHE` speedup, Gemini Live `/ws/live` spoken PCM probes, and multi-provider ASR/TTS comparisons.
- **28-Case Product & Service Matrix:** `backend/evals/matrix_cases.json` (served at `GET /evals/matrix` and runnable via `backend/evals/run_matrix.py`) benchmarking all `18` catalog SKUs across `5` families plus `10` operational services on unit economics (`% of MRR`), tool accuracy, and RAG grounding.
- **Unified Test Runner:** `scripts/run_all_tests.sh` supporting default offline checks (`₹0`), `--live` (offline + live multi-turn evals), and `--live-full` (offline + full 18-case/Live WS/Speech/Multi-Turn benchmark).
- **Unit Test Suite:** `47` unit tests across `7` test files in `backend/tests/` (`test_matrix.py`, `test_providers.py`, `test_security_and_multiturn.py`, `test_speech_normalization.py`, `test_telephony.py`, `test_tool_contracts.py`, `test_vobiz.py`).

## Justdial Knowledge & Catalog Highlights

- **18 MSME & Voice AI Packages (catalog.json):** Spanning *Discovery & Listings* (`JD Verified Free Listing`, `JD Tier II & III Growth Listing`, `JD Top Position Package`, `JD Multi-City & National Campaign`, `Universal Business Listing`), *Merchant Ops & CRM* (`JD Business Suite`, `JD Sixer Pack` 6-in-1 suite, `JD Analytics & ORM Pro`), *Voice AI & Automation* (`Merchant Call Assist`, `Smart Assist 24/7 Voice Agent`, `JD AI Review Response Pack`), *Storefront & JD Pay* (`JD Omni Starter`, `JD Omni Enterprise + Microsite`, `JD Pay`), and *B2B & Biz Boosters* (`JD Mart`, `Biz Boosters`, `JD Rating & Trust Certification`, `JD Conversational RFQ Booster`).
- **Supplemental Knowledge Docs (backend/data/docs/):**
  - `support-voice-ai.md`: 3-Phase AI Support Roadmap (Ticket Bot → Chat Deflection → 24/7 Voice AI), 600/day WhatsApp Instant KYC & signboard/visiting-card OCR (`PAN`, `Passport`, `Driving Licence`, `Voter ID`), `JD Verified` vs. `JD Trust` badges, and AI lead qualification.
  - `jd-genie.md`: Verified local-business quote ranges in `₹` across trending Indian categories (Pune Solar, Mumbai Spine Care, Delhi NCR AC Repair, Bengaluru Coworking, Jaipur Bridal, Ahmedabad Travel).

## Run Locally

```bash
# 1. Backend (port 8100)
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env   # set GEMINI_API_KEY, ELEVENLABS_API_KEY (and optionally OPENAI_API_KEY)
uvicorn app.main:app --reload --port 8100

# 2. Frontend (from repo root, port 8200)
python3 serve_nocache.py 8200 justdial-voice-hub
```

Open:

- Storefront + Widget: <http://localhost:8200>
- Playground Workbench: <http://localhost:8200/playground/playground.html>
- Live Voice Agent: <http://localhost:8200/playground/voice.html>
- Phone Hotline: <http://localhost:8200/playground/hotline.html>
- 2D RAG Explorer: <http://localhost:8200/playground/rag.html>
