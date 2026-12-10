# Night Watch

Real-time fraud rule engine for Byte City Mission 01.

## How it works
1. `app/validation.py` rejects bad requests with the specified error codes.
2. `app/main.py` keeps one worker per night, so events run in `seq` order; handles duplicates, gaps and concurrency.
3. `app/compiler.py` uses an LLM to turn English rules into JSON conditions (cached by text).
4. `app/engine.py` runs the rules and keeps balances, holds and freezes. No LLM is involved in decisions.
5. `app/features.py` is the keyword table (facts and features).

## Tech stack
Python, FastAPI, Uvicorn, HTTPX, and an LLM through an OpenAI-compatible API (TODO: name the provider and model).

## Setup and run
    pip install -r requirements.txt
    # set the variables listed in .env.example
    uvicorn app.main:app --env-file .env --port 8000


## Test
    python -m tests.test_night0          # engine, ordering, errors (no key needed)
    python -m tests.test_night0 --llm    # also the real rule compiler

## AI tools used
- Claude (Anthropic): wrote the initial implementation with the team
- TODO: any other assistants, and the LLM used for rule compilation

## Assumption
When several rules match: the most severe decision wins, and reason codes of all matched rules are listed in evaluation order.
