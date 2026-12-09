# Justdial Voice Agent backend

FastAPI backend for the Justdial Voice LLM PM Workbench (`../playground/` and `../justdial-voice-hub/`).

## Setup

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Keys are read from the workspace `.env` (one level up): `OPENAI_API_KEY`,
`GEMINI_API_KEY`, `ELEVENLABS_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`,
plus telephony credentials (`VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN`,
`VOBIZ_PHONE_NUMBER`, `VOBIZ_MODE`, `PHONE_DEMO_PIN`). No keys are ever logged.

To keep public web endpoints in Strict BYO-Key mode (`GET /health` reports
`keys_env` false) while enabling direct `+91` inbound calls, set dedicated
`INBOUND_GEMINI_API_KEY`, `INBOUND_ELEVENLABS_API_KEY`, and
`INBOUND_DEEPGRAM_API_KEY` env vars on the server. Set `INBOUND_ADMIN_KEY`
(or `VOBIZ_AUTH_TOKEN`) to protect `POST/DELETE /telephony/inbound_config`
against unauthenticated updates (`X-Inbound-Admin-Key` or `X-Vobiz-Auth-Token`).

## Build the corpus (Phase 0)

```bash
python -m app.scraping.scrape          # catalog.json -> data/docs/*.md
python -m app.scraping.build_context   # data/docs/*.md -> data/context.md
```

Produces 27 docs (7 topic docs + 2 supplemental Justdial docs + 18 product docs) and a single `context.md`
(\~9.2k words) used as the RAGless payload.

## Run the API

```bash
uvicorn app.main:app --reload --port 8100
curl localhost:8100/health
curl localhost:8100/telephony/status
```

`/health` reports which public web keys are present, the embedding profile, and whether the
corpus is built. `/telephony/status` reports Vobiz configuration, active stream/gather mode,
`gemini_env_ready`, and `demo_pin`.

## Tests & Benchmarks

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m evals.run_eval --no-judge --live-ws --speech-bench
```

## Config

- `EMBEDDING_PROFILE` = `gemini` (`gemini-embedding-2` 3072-d + Gemini rerank, default),
  `light` (OpenAI embeddings + LLM rerank, Railway-friendly), or `rich` (local
  sentence-transformers + cross-encoder). Used from Phase 3.
- `VOBIZ_MODE` = `stream` (default, `/ws/vobiz` Gemini Live / per-call `cascaded_stream`) or `gather` (HTTP webhook fallback).
