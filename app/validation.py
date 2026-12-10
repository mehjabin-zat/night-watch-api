"""Checks one request. Returns None if valid, otherwise an error code."""
import re
from datetime import datetime, date

TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00")
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}


class Bad(Exception):
    def __init__(self, code):
        self.code = code


def need(obj, key):
    if obj.get(key) is None:
        raise Bad("MISSING_FIELD")
    return obj[key]


def check(ok):
    if not ok:
        raise Bad("INVALID_FIELD")


# field kinds
def s(v):
    check(isinstance(v, str))

def i(v):                      # whole number, zero or more (bool is not a number)
    check(type(v) is int and v >= 0)

def pos(v):
    check(type(v) is int and v > 0)

def boolean(v):
    check(type(v) is bool)

def ts(v):
    check(isinstance(v, str) and TS.fullmatch(v) is not None)
    try:
        datetime.fromisoformat(v)
    except ValueError:
        raise Bad("INVALID_FIELD")

def one_of(*values):
    def f(v):
        check(isinstance(v, str) and v in values)
    return f

def block(fields):
    def f(v):
        check(isinstance(v, dict))
        for key, kind in fields.items():
            kind(need(v, key))
    return f


customer = block({
    "id": s,
    "segment": one_of("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "age_band": one_of("18-25", "26-35", "36-45", "46-59", "60+"),
    "account_age_days": i, "last_active_days": i, "avg_monthly_out": i, "home_geo": s})


def counterparty(v):
    block({"account_id": s, "bank": s, "name": s})(v)
    if "first_seen" not in v:          # key is required, null is allowed
        raise Bad("MISSING_FIELD")
    first = v["first_seen"]
    if first is not None:
        check(isinstance(first, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", first) is not None)
        try:
            date.fromisoformat(first)
        except ValueError:
            raise Bad("INVALID_FIELD")


def ruleset(v):
    block({"version": s,
           "default": block({"decision": one_of(*DECISIONS), "reason": one_of(*REASONS)})})(v)
    rules = need(v, "rules")
    check(isinstance(rules, list))
    for rule in rules:
        block({"id": s, "priority": lambda x: check(type(x) is int),
               "enabled": boolean, "text": s})(rule)


def accounts(v):
    check(isinstance(v, list))
    for a in v:
        block({"account_id": s, "customer_id": s, "balance": i})(a)


config = block({"night_start": ts, "night_end": ts, "hold_capacity_per_hour": i,
                "gap_timeout_ms": i, "accounts": accounts, "rules": ruleset})

money = {"customer": customer, "account_id": s, "amount": pos}

FIELDS = {
    "SESSION_START": {"config": config},
    "RULES_UPDATE": {"rules": ruleset},
    "SESSION_END": {},
    "ANALYST_VERDICT": {"ref_seq": pos, "verdict": one_of("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {"customer": customer,
                        "beneficiary": block({"account_id": s, "bank": s, "name": s})},
    "BILL_PAY": {**money, "biller_category": s},
    "CARD_TXN": {**money, "card_id": s, "entry_mode": one_of("ONLINE", "POS"),
                 "merchant": block({"id": s, "category": s, "country": s})},
    "DEVICE_CHANGE": {"customer": customer, "old_device_id": s, "new_device_id": s},
    "LOGIN": {"customer": customer, "device_id": s, "geo": s, "success": boolean},
    "MFS_CASHOUT": {**money, "agent_id": s, "geo": s},
    "PASSWORD_RESET": {"customer": customer, "device_id": s, "method": s},
    "REMITTANCE_IN": {**money, "source_country": s},
    "SALARY_CREDIT": {**money, "source": s},
    "SIM_SWAP": {"customer": customer},
    "TRANSFER": {**money, "rail": one_of("NPSB", "BEFTN", "RTGS", "INTERNAL"),
                 "device_id": s, "geo": s, "counterparty": counterparty},
}


def validate(event):
    try:
        kind = need(event, "type")
        s(kind)
        if kind not in FIELDS:
            raise Bad("UNKNOWN_TYPE")
        s(need(event, "session_id"))
        pos(need(event, "seq"))
        ts(need(event, "ts"))
        ts(need(event, "received_at"))
        for key, check_field in FIELDS[kind].items():
            check_field(need(event, key))
        if kind in ("TRANSFER", "MFS_CASHOUT") and event.get("memo") is not None:
            s(event["memo"])
    except Bad as e:
        return e.code
    return None
