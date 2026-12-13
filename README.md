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
   - **Playground (playground.html):** Batch vs. Streaming comparison, **3 Justdial Journeys** (*Consumer Discovery*, *Merchant Growth*, *Merchant Activation & Support*) + **`English | Hinglish` switch**, Journey-scoped **Quick SKU/Service Launcher**, RAG vs. RAG-less vs. None toggle, top-k & rerank controls, collapsed Prompt/Tool accordions, context/token inspector, ₹ unit-economics telemetry (**Selected SKU MRR** & **% of MRR**), live Leads & Tickets CRM/Support panel, and per-stage latency bars.
   - **Live Voice (voice.html):** 3 Justdial Journeys + `English | Hinglish` switch, Cascaded mic → VAD → ASR → LLM → TTS loop with echo-aware barge-in, Gemini Live Speech-to-Speech (`/ws/live`), and per-stage Time-to-First-Audio (TTFA) pie chart.
   - **Phone Hotline (hotline.html):** Dedicated Vobiz India `+91` telephony console with 3 Journeys + `English | Hinglish` switch, per-call switching between **Live S2S (Gemini Live)** and **Cascaded Stream** (zero-transcode `24 kHz` PCM `<Stream>` WebSocket + `<Gather>` webhook fallback), Engine A/B p50 TTFA comparison, 7-slice TTFA pie chart, inbound profile override, JSON call trace export, and `verify_caller_pin` auth gate.
   - **RAG Explorer (rag.html):** Interactive 2D PCA + KMeans cluster scatter plot over `215` indexed chunks with live query projection, retrieved-chunk connectors, shared `API keys` modal, and a Journey-scoped **Quick Launcher** (`GET /evals/matrix`).
3. **FastAPI Backend (backend/):**
   - **LLM Orchestrator (app/llm/):** Supports Gemini (`gemini-3.5-flash-lite`, `gemini-3.1-pro-preview`) and OpenAI (`gpt-4o-mini`, `gpt-4o`) with verbatim + summarized conversation memory and native tool calling.
   - **Tool Registry (app/tools/):** **15** deterministic tools across cart, pricing, annual savings, sorting, product resolution, verified JD Genie quote lookup, lead qualification, support ticketing (`JD-` / `JD-LD-` / `JD-TKT-` IDs), and PIN-gated phone authorization (`verify_caller_pin` with Hindi/English spoken PIN parsing).
   - **RAG Pipeline (app/rag/):** Prebuilt FAISS `IndexFlatIP` over `215` chunks (`3072`-d `gemini-embedding-2` by default, with `light` OpenAI and `rich` local MiniLM profiles also supported) + LLM/cross-encoder reranking.
   - **Speech (app/asr/, app/tts/, app/audio.py):** Swappable ASR & TTS across **Deepgram** (`nova-3` `language=multi` / `aura-2`), **Cartesia** (`sonic-3` TTS), **ElevenLabs** (`scribe_v1` / `eleven_flash_v2_5`, default voice `Monika (Indian)`), **Gemini** (`gemini-3.5-flash-lite` / `gemini-3.8-flash-lite-tts`), **OpenAI**, and **Browser Web Speech API** — with native `pcm_24000` streaming output and zero-`ffmpeg` `is_pcm16_wav()` bypass.
   - **Telephony (app/telephony/):** Vobiz India REST outbound dialing, `/telephony/answer` XML routing, `VobizStreamRelay` (`Gemini Live` `/ws/vobiz`), and `CascadedStreamSession` (server RMS VAD + `clearAudio` barge-in + sentence-streaming TTS).

## Evaluation, Benchmarks & Tests

- **Benchmark Report:** [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) — 16-case RAG vs. RAG-less eval (`evals/run_eval.py`), `_QUERY_CACHE` speedup, Gemini Live `/ws/live` spoken PCM probes, and multi-provider ASR/TTS comparisons.
- **28-Case Product & Service Matrix:** `backend/evals/matrix_cases.json` (served at `GET /evals/matrix` and runnable via `backend/evals/run_matrix.py`) benchmarking all `18` catalog SKUs across `5` families plus `10` operational services on unit economics (`% of MRR`), tool accuracy, and RAG grounding.
- **Unit Test Suite:** `37` unit tests across `5` files in `backend/tests/` (`test_matrix.py`, `test_providers.py`, `test_speech_normalization.py`, `test_telephony.py`, `test_vobiz.py`).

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
