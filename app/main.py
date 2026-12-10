"""HTTP layer: /health, /decide, ordering of events and duplicates."""
import asyncio
import json
import logging
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import compiler
from .engine import Night, ack, MONEY_IN
from .features import OUT
from .validation import validate

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("night-watch")
app = FastAPI()
sessions = {}


def error(status, code):
    return status, {"error": code}


class Session:
    """One night. A single worker task processes its events strictly in seq order,
    so two requests can never change a balance at the same time."""

    def __init__(self, config):
        self.night = Night(config)
        self.gap = config["gap_timeout_ms"] / 1000
        self.accounts = set(self.night.balance)
        self.next = 1
        self.done = {}              # seq -> (payload, (status, body))
        self.waiting = {}           # seq -> (payload, event, future, arrival time)
        self.wake = asyncio.Event()
        self.worker = None

    async def submit(self, event, payload):
        seq = event["seq"]
        if seq in self.done:
            old_payload, answer = self.done[seq]
            return answer if payload == old_payload else error(409, "PAYLOAD_MISMATCH")
        if seq < self.next:
            return error(409, "STALE_SEQ")
        if seq in self.waiting:
            old_payload, _, future, _ = self.waiting[seq]
            if payload != old_payload:
                return error(409, "PAYLOAD_MISMATCH")
        else:
            future = asyncio.get_running_loop().create_future()
            self.waiting[seq] = (payload, event, future, time.monotonic())
            if event["type"] == "RULES_UPDATE":            # start compiling early
                task = asyncio.create_task(compiler.compile_ruleset(event["rules"]))
                task.add_done_callback(lambda t: t.exception())
            self.wake.set()
            if self.worker is None or self.worker.done():
                self.worker = asyncio.create_task(self.run())
        return await asyncio.shield(future)

    async def run(self):
        while self.waiting:
            if self.next not in self.waiting:
                oldest = min(w[3] for w in self.waiting.values())
                left = oldest + self.gap - time.monotonic()
                if left > 0:
                    self.wake.clear()
                    try:
                        await asyncio.wait_for(self.wake.wait(), left)
                    except asyncio.TimeoutError:
                        pass
                    continue
                self.next = min(self.waiting)               # give up on the missing ones
            seq = self.next
            payload, event, future, _ = self.waiting[seq]
            try:
                answer = await self.process(event)
            except Exception:
                log.exception("failed on seq %s", seq)
                answer = error(500, "INTERNAL")
            self.done[seq] = (payload, answer)
            del self.waiting[seq]
            self.next = seq + 1
            future.set_result(answer)

    async def process(self, event):
        kind = event["type"]
        if kind in ("SESSION_START", "RULES_UPDATE"):
            ruleset = event["config"]["rules"] if kind == "SESSION_START" else event["rules"]
            self.night.history.append(event)
            try:
                rules = await compiler.compile_ruleset(ruleset)
            except Exception as e:
                log.warning("compilation failed: %r", e)
                return error(422, "COMPILATION_FAILED")      # old rules stay
            self.night.rules, self.night.default = rules, ruleset["default"]
            return 200, ack()
        return 200, self.night.handle(event)


async def decide_event(event):
    code = validate(event)
    if code:
        return error(400, code)
    session = sessions.get(event["session_id"])
    if session is None:
        if event["type"] != "SESSION_START" or event["seq"] != 1:
            return error(400, "UNKNOWN_SESSION")
        session = sessions[event["session_id"]] = Session(event["config"])
    if event["type"] in OUT or event["type"] in MONEY_IN:
        if event["account_id"] not in session.accounts:
            return error(400, "UNKNOWN_ACCOUNT")
        if (event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
                and event["counterparty"]["account_id"] not in session.accounts):
            return error(400, "UNKNOWN_ACCOUNT")
    payload = json.dumps(event, sort_keys=True)
    return await session.submit(event, payload)


def reject_constant(_):
    raise ValueError("NaN and Infinity are not JSON")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        event = json.loads(await request.body(), parse_constant=reject_constant)
        if not isinstance(event, dict):
            raise ValueError("not an object")
    except (ValueError, RecursionError):
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    status, body = await decide_event(event)
    return JSONResponse(body, status_code=status)
