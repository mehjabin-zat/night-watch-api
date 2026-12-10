"""Replays Night 0 and behaviour checks.  Run:  python -m tests.test_night0
By default a stand-in compiler is used (no API key needed).
With --llm the real LLM compiler is tested (needs LLM_* variables)."""
import asyncio
import copy
import json
import sys

from dotenv import load_dotenv

from app import compiler, main

load_dotenv()                      # reads .env for the --llm test


def leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


# What Rule Language section 1.7 says Night 0's rules compile to.
ATO2 = {"id": "R-ATO-02", "stop": True,
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", True),
                         {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]}}
ATO3 = {"id": "R-ATO-03", "stop": False,
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "when": {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]}}


async def stand_in(ruleset):
    return [{"R-ATO-02": ATO2, "R-ATO-03": ATO3}[r["id"]] for r in ruleset["rules"] if r["enabled"]]


night = json.load(open("tests/night0.json", encoding="utf-8"))
deliveries = night["deliveries"]


async def night0(session_id):
    async def send(d, delay=0):
        await asyncio.sleep(delay)
        event = dict(copy.deepcopy(d["event"]), session_id=session_id)
        status, body = await main.decide_event(event)
        want = d["body"]
        got = {k: body.get(k) for k in want if k != "explanation"}
        assert status == d["status"] and got == {k: v for k, v in want.items() if k != "explanation"}, \
            (event["seq"], status, body)

    await send(deliveries[0])
    await send(deliveries[1])
    await asyncio.gather(send(deliveries[3]), send(deliveries[2], 0.05))   # seq 4 before seq 3
    for d in deliveries[4:]:
        await send(d)
    await send(deliveries[5])                                              # duplicate


async def behaviour():
    start = copy.deepcopy(deliveries[0]["event"])
    start["session_id"] = "T"
    start["config"]["rules"]["rules"] = []
    assert (await main.decide_event(start))[0] == 200
    base = dict(copy.deepcopy(deliveries[5]["event"]), session_id="T")

    def transfer(seq, amount=30000):
        return dict(base, seq=seq, amount=amount)

    # rush: 80000 balance allows only two of five 30000 transfers
    results = await asyncio.gather(*(main.decide_event(transfer(n)) for n in (6, 3, 2, 5, 4)))
    assert sorted(b["decision"] for _, b in results) == ["APPROVE"] * 2 + ["DECLINE"] * 3, results
    # gap: seq 7 lost, 8 is answered after the timeout, late 7 is stale
    assert (await main.decide_event(transfer(8, 1)))[0] == 200
    assert (await main.decide_event(transfer(7)))[1] == {"error": "STALE_SEQ"}
    assert (await main.decide_event(transfer(8, 2)))[1] == {"error": "PAYLOAD_MISMATCH"}
    assert (await main.decide_event(transfer(9, -1)))[1] == {"error": "INVALID_FIELD"}
    assert (await main.decide_event(dict(transfer(9), type="X")))[1] == {"error": "UNKNOWN_TYPE"}
    assert (await main.decide_event(dict(transfer(9), session_id="no")))[1] == {"error": "UNKNOWN_SESSION"}
    assert (await main.decide_event(dict(transfer(9), account_id="A-0")))[1] == {"error": "UNKNOWN_ACCOUNT"}


async def run():
    if "--llm" not in sys.argv:
        compiler.compile_ruleset = stand_in
    else:
        for ruleset in (deliveries[0]["event"]["config"]["rules"], deliveries[4]["event"]["rules"]):
            for rule in await compiler.compile_ruleset(ruleset):
                print(json.dumps(rule))
    await asyncio.gather(night0("S-A"), night0("S-B"))
    await behaviour()
    print("ALL CHECKS PASSED")


asyncio.run(run())
