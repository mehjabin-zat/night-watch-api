# Night Watch API

Byte City AI Hackathon (RUET CSE Fest 2K27), Mission 01.

## Project Overview
Night Watch is a real-time banking fraud decision service. It receives banking
events (sessions, logins, SIM swaps, transfers, rule updates) over HTTP and
returns a decision (APPROVE / HOLD / DECLINE) with reason codes, matched rules
and the updated balance.

Fraud rules are written in plain English. An LLM compiles them into the exact
Rule Language JSON, and a deterministic engine applies them to each event.

## Tech Stack
- Python 3.10, FastAPI, Uvicorn
- httpx (async HTTP client), python-dotenv
- Google Gemini API (gemini-3.5-flash-lite) through its OpenAI-compatible endpoint,
  used only to compile English rules into rule JSON
- Hosted on Render (free tier)

## Features
- Each session (banking night) processes events one at a time in `seq` order,
  so two payments cannot spend the same money.
- Duplicate events receive exactly the saved original response.
- A missing sequence number is waited for 1.5 s, then skipped.
- Rule compilation failure returns HTTP 422 with `COMPILATION_FAILED`.
- Multiple sessions run independently.
- When several rules match, the strictest decision wins and all matched
  reasons are listed (our assumption from the spec).

## Setup Instructions
pip install -r requirements.txt
copy .env.example .env # then fill in LLM_API_KEY and LLM_MODEL
uvicorn app.main:app --host 0.0.0.0 --port 8000
python -m tests.test_night0 # offline check, no key needed
python -m tests.test_night0 --llm # with the real compiler

Environment variables: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`.

## API Endpoints
- `GET /health` returns `{"status":"ok"}`
- `POST /decide` receives one event and returns the decision JSON

## AI Tools Used
- Claude (Anthropic): coding assistant for the backend, tests and debugging
- ChatGPT
- Google Gemini API: runtime rule compiler

## Open-Source Libraries
FastAPI, Uvicorn, httpx, python-dotenv.

## Team Members
- Tasnuva Mehjabin: backend and deployment
- Ohona Rahman: rule compiler and engine rules
- Mahia Jannat Atri and Tanzeem Tabassum: requirements checklist, README