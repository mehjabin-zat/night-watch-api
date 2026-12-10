"""Turns English rule texts into JSON conditions using an LLM.
Any OpenAI-compatible API works. A second provider can be set as backup."""
import asyncio
import json
import logging
import os
import time

import httpx

from .features import BUILTINS, EVENT_FIELDS
from .validation import DECISIONS, REASONS

log = logging.getLogger("compiler")
BUDGET_SECONDS = 7.0          # the grader gives 8 seconds
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
cache = {}                    # rule text -> compiled rule (without id)
running = {}                  # texts being compiled right now -> task

KEYWORDS = open(os.path.join(os.path.dirname(__file__), "keywords.txt"), encoding="utf-8").read()

PROMPT = f"""You compile bank fraud rules written in English into JSON. Translate exactly.
Never fix, improve or add anything, even if a rule looks like a mistake.

OUTPUT: {{"rules":[{{"id":..., "when": CONDITION, "then": {{"decision":"APPROVE|HOLD|DECLINE",
"reason":"{'|'.join(sorted(REASONS))}", "freeze": bool}}, "stop": bool}}]}}
CONDITION is {{"fact":keyword,"op":op,"value":v}} or {{"all":[...]}} or {{"any":[...]}} or {{"not":CONDITION}}
ops: {', '.join(sorted(OPS))}

WORDING
- "X or more"/"at least X" = gte. "X or less"/"no more than X" = lte. "more than X" = gt. "less than X" = lt.
- "is not equal to"/"is something other than" = neq. "is one of" = in. "is none of these" = not_in.
- "contains any of these, ignoring case" = contains_any. "is missing or null" = is_missing.
- "it is not the case that ..." = not, over the whole group it covers.
- An empty list or group is kept empty: {{"all":[]}}, {{"any":[]}}, or "value":[].
- Keep value types exactly: "the number 1" is 1, "the string \\"7000\\"" is "7000". true/false are booleans.
- Quoted text values are copied exactly (case, spacing, Bangla). Enum values use the code: e.g. "elderly customers" = event.customer.segment eq "ELDERLY".
- "keep checking the rest" = stop false. "don't check any further rules" = stop true. freeze is true only if the text says freeze the account.
- "with no fraud reason" = NONE.
- If a text mentions something with no keyword below (a risk score, an undefined time window), use the fact "unknown.value". Never use a similar keyword instead.

EXAMPLE TEXT: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
EXAMPLE OUTPUT: {{"when":{{"all":[{{"fact":"f.failed_logins_45m","op":"gte","value":2}},{{"fact":"f.mins_since_sim_swap","op":"lte","value":60}}]}},"then":{{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false}},"stop":false}}

KEYWORDS
Event fields: {', '.join('event.' + f for f in EVENT_FIELDS)}
Event type values: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY
Built-in facts: {', '.join(BUILTINS)}
{KEYWORDS}
"""


def providers():
    for suffix in ("", "_2"):
        key = os.getenv("LLM_API_KEY" + suffix)
        if key:
            yield (os.getenv("LLM_BASE_URL" + suffix, "").rstrip("/"),
                   key, os.getenv("LLM_MODEL" + suffix, ""))


def good_condition(c):
    if not isinstance(c, dict):
        return False
    for key in ("all", "any"):
        if key in c:
            return isinstance(c[key], list) and all(good_condition(x) for x in c[key])
    if "not" in c:
        return good_condition(c["not"])
    return isinstance(c.get("fact"), str) and c.get("op") in OPS


def good_rule(r):
    then = r.get("then") or {}
    return (good_condition(r.get("when")) and then.get("decision") in DECISIONS
            and then.get("reason") in REASONS and type(then.get("freeze")) is bool
            and type(r.get("stop")) is bool)


async def ask(provider, rules, timeout):
    base, key, model = provider
    texts = [{"id": r["id"], "text": r["text"]} for r in rules]
    async with httpx.AsyncClient(timeout=timeout) as client:
        reply = await client.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0,
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": PROMPT},
                               {"role": "user", "content": json.dumps({"rules": texts}, ensure_ascii=False)}]})
        reply.raise_for_status()
    out = json.loads(reply.json()["choices"][0]["message"]["content"])
    by_id = {r.get("id"): r for r in out["rules"]}
    result = {}
    for rule in rules:
        compiled = by_id[rule["id"]]
        if not good_rule(compiled):
            raise ValueError(f"bad compiled rule {rule['id']}")
        result[rule["text"]] = {k: compiled[k] for k in ("when", "then", "stop")}
    return result


async def fill_cache(rules):
    todo = [r for r in rules if r["text"] not in cache]
    available = list(providers())
    if not todo:
        return
    if not available:
        raise RuntimeError("LLM_API_KEY is not set")
    deadline = time.monotonic() + BUDGET_SECONDS
    attempt = 0
    while deadline - time.monotonic() > 1.0:
        provider = available[attempt % len(available)]
        left = deadline - time.monotonic()
        # leave time for the backup on the first try
        timeout = min(left, 4.5) if attempt == 0 else left
        try:
            cache.update(await asyncio.wait_for(ask(provider, todo, timeout), timeout))
            return
        except Exception as e:
            log.warning("compile attempt %s failed: %r", attempt + 1, e)
            attempt += 1
            await asyncio.sleep(0.5)
    raise RuntimeError("could not compile rules in time")


async def compile_ruleset(ruleset):
    """Returns compiled enabled rules in evaluation order. Raises if it cannot."""
    enabled = sorted((r for r in ruleset["rules"] if r["enabled"]),
                     key=lambda r: (r["priority"], r["id"]))
    # the same ruleset asked for twice at once costs only one LLM call
    key = tuple(r["text"] for r in enabled)
    task = running.get(key)
    if task is None:
        task = running[key] = asyncio.create_task(fill_cache(enabled))
        task.add_done_callback(lambda _: running.pop(key, None))
    await asyncio.shield(task)
    return [{"id": r["id"], **cache[r["text"]]} for r in enabled]
