"""Evaluates compiled rules, and keeps the bank state of one night."""
import unicodedata

from .features import FEATURES, BUILTINS, EVENT_FIELDS, OUT, get, number, feature, builtin

MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def same(a, b):
    """Strict equality: true is not 1, "7000" is not 7000."""
    if number(a) and number(b):
        return a == b
    return type(a) is type(b) and a == b


def fold(text):
    return unicodedata.normalize("NFC", text).lower()


def matches(cond, read):
    if "all" in cond:
        return all(matches(c, read) for c in cond["all"])
    if "any" in cond:
        return any(matches(c, read) for c in cond["any"])
    if "not" in cond:
        return not matches(cond["not"], read)
    fact, op, want = read(cond["fact"]), cond["op"], cond.get("value")
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op in ("eq", "neq"):
        comparable = (number(fact) and number(want)) or type(fact) is type(want)
        return comparable and (same(fact, want) == (op == "eq"))
    if op in ("gt", "gte", "lt", "lte"):
        if not (number(fact) and number(want)):
            return False
        return {"gt": fact > want, "gte": fact >= want,
                "lt": fact < want, "lte": fact <= want}[op]
    if op in ("in", "not_in"):
        if not isinstance(want, list):
            return False
        return any(same(fact, w) for w in want) == (op == "in")
    if op == "contains_any":
        return (isinstance(fact, str) and isinstance(want, list)
                and any(isinstance(w, str) and fold(w) in fold(fact) for w in want))
    return False


def facts_used(cond):
    for key in ("all", "any"):
        if key in cond:
            return [f for c in cond[key] for f in facts_used(c)]
    if "not" in cond:
        return facts_used(cond["not"])
    return [cond["fact"]]


def combine(matched, default):
    """How several matched rules become one answer.
    NOTE: the problem pack does not spell this out. Our reading: the most severe decision
    wins; reason codes are those of all matched rules, in evaluation order, without repeats."""
    if not matched:
        return default["decision"], [default["reason"]]
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.get)
    reasons = list(dict.fromkeys(r["then"]["reason"] for r in matched
                                 if r["then"]["reason"] != "NONE"))
    return decision, reasons or ["NONE"]


class Night:
    def __init__(self, config):
        self.balance = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.capacity = config["hold_capacity_per_hour"]
        self.default = config["rules"]["default"]
        self.rules = []              # compiled, enabled, in evaluation order
        self.history = []            # processed events, in seq order
        self.frozen = set()
        self.holds = {}              # seq -> held event, while the hold is open
        self.holds_per_hour = {}
        self.transfers = {}          # seq -> payee account, for analyst verdicts
        self.fraud_payees = set()

    def handle(self, event):
        kind = event["type"]
        if kind in MONEY_IN:
            response = self.money_in(event)
        elif kind in OUT:
            response = self.money_out(event)
        else:
            if kind == "ANALYST_VERDICT":
                self.verdict(event)
            response = ack()
        self.history.append(event)
        return response

    def money_in(self, event):
        acc = event["account_id"]
        self.balance[acc] += event["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                "actions": [], "balance_after": self.balance[acc],
                "explanation": "APPROVE: incoming money is always credited."}

    def money_out(self, event):
        acc, amount = event["account_id"], event["amount"]
        if event["type"] == "TRANSFER":
            self.transfers[event["seq"]] = event["counterparty"]["account_id"]
        if acc in self.frozen:
            return self.refuse(acc, "ACCOUNT_FROZEN")
        if self.balance[acc] < amount:
            return self.refuse(acc, "INSUFFICIENT_FUNDS")

        cache = {}

        def read(name):
            if name not in cache:
                if name in FEATURES:
                    cache[name] = feature(name, event, self.history)
                elif name in BUILTINS:
                    cache[name] = builtin(name, event, self.history,
                                          self.balance[acc], self.fraud_payees)
                elif name.startswith("event.") and name[6:] in EVENT_FIELDS:
                    cache[name] = get(event, name[6:])
                else:
                    cache[name] = None           # not in the keyword table
            return cache[name]

        # every fact any enabled rule reads, even rules we never reach
        facts = {n: read(n) for r in self.rules for n in facts_used(r["when"])
                 if n in FEATURES or n in BUILTINS}
        matched = []
        for rule in self.rules:
            if matches(rule["when"], read):
                matched.append(rule)
                if rule["stop"]:
                    break
        decision, reasons = combine(matched, self.default)

        hour = event["ts"][:13]
        if decision == "HOLD":
            if self.holds_per_hour.get(hour, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_per_hour[hour] = self.holds_per_hour.get(hour, 0) + 1

        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"]
                                         for r in matched):
            self.frozen.add(acc)
            actions = [{"type": "FREEZE", "account_id": acc}]

        if decision in ("APPROVE", "HOLD"):
            self.balance[acc] -= amount
        if decision == "APPROVE":
            self.credit_internal(event)
        if decision == "HOLD":
            self.holds[event["seq"]] = event

        ids = [r["id"] for r in matched]
        shown = ", ".join(f"{k}={v}" for k, v in facts.items()) or "none"
        return {"decision": decision, "reason_codes": reasons, "matched_rules": ids,
                "actions": actions, "balance_after": self.balance[acc], "facts": facts,
                "explanation": f"{decision} by {', '.join(ids) or 'default'} "
                               f"({', '.join(reasons)}); facts: {shown}."}

    def refuse(self, acc, code):
        return {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [],
                "actions": [], "balance_after": self.balance[acc],
                "explanation": f"DECLINE: {code}."}

    def credit_internal(self, event):
        if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
            self.balance[event["counterparty"]["account_id"]] += event["amount"]

    def verdict(self, event):
        ref, fraud = event["ref_seq"], event["verdict"] == "FRAUD"
        if fraud and ref in self.transfers:
            self.fraud_payees.add(self.transfers[ref])
        held = self.holds.pop(ref, None)
        if held:
            if fraud:
                self.balance[held["account_id"]] += held["amount"]     # released
            else:
                self.credit_internal(held)                             # captured


def ack():
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
