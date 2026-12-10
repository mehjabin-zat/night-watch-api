"""The keyword table: every fact and feature a rule is allowed to read.
A value of None means "missing"."""
from datetime import datetime, date

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
TR, MFS, CARD, LOGIN = ("TRANSFER",), ("MFS_CASHOUT",), ("CARD_TXN",), ("LOGIN",)
ACC, CUST, CARDK, DEV, PAYEE = ("account_id", "customer.id", "card_id",
                                "device_id", "counterparty.account_id")


def get(event, path):
    value = event
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def number(v):
    return type(v) in (int, float)


# filters on past events
def failed(e): return e.get("success") is False
def succeeded(e): return e.get("success") is True
def big(e): return number(e.get("amount")) and e["amount"] >= 10000
def small(e): return number(e.get("amount")) and e["amount"] <= 100
def new_payee(e): return get(e, "counterparty.first_seen") is None


def F(op, types, key, window=None, field=None, where=None, inc=False):
    return dict(op=op, types=types, key=key, window=window, field=field, where=where, inc=inc)


FEATURES = {
    "f.agents_90m": F("distinct", MFS, ACC, 90, "agent_id", inc=True),
    "f.bills_20m": F("count", ("BILL_PAY",), ACC, 20),
    "f.card_30m": F("count", CARD, CARDK, 30),
    "f.card_cnt_5m": F("count", CARD, CARDK, 5),
    "f.card_count_10m": F("count", CARD, CARDK, 10),
    "f.card_txn_15m": F("count", CARD, CARDK, 15),
    "f.card_max_120m": F("max", CARD, CARDK, 120, "amount", inc=True),
    "f.card_max_30m": F("max", CARD, CARDK, 30, "amount"),
    "f.cash_count_60m": F("count", MFS, CUST, 60),
    "f.cash_max_45m": F("max", MFS, ACC, 45, "amount"),
    "f.cashouts_10m": F("count", MFS, ACC, 10),
    "f.cp_senders_30m": F("distinct", TR, PAYEE, 30, "account_id", inc=True),
    "f.cust_amt_60m": F("sum", ("TRANSFER", "LOGIN"), CUST, 60, "amount"),
    "f.dev_big_60m": F("count", ("TRANSFER", "MFS_CASHOUT"), DEV, 60, where=big),
    "f.dev_fail_30m": F("count", LOGIN, DEV, 30, where=failed),
    "f.dev_people_60m": F("distinct", ("LOGIN", "TRANSFER"), DEV, 60, "customer.id"),
    "f.devices_60m": F("distinct", LOGIN, CUST, 60, "device_id"),
    "f.failed_25m": F("count", LOGIN, CUST, 25, where=failed),
    "f.last_memo": F("last", TR, ACC, field="memo"),
    "f.last_out_memo": F("last", ("TRANSFER", "MFS_CASHOUT"), ACC, field="memo"),
    "f.last_reset_method": F("last", ("PASSWORD_RESET",), CUST, field="method"),
    "f.mins_since_device_change": F("since", ("DEVICE_CHANGE",), CUST),
    "f.mins_since_fail": F("since", LOGIN, CUST, where=failed),
    "f.mins_since_login": F("since", LOGIN, CUST, where=succeeded),
    "f.mins_since_out": F("since", OUT, ACC),
    "f.mins_since_reset": F("since", ("PASSWORD_RESET",), CUST),
    "f.mins_since_sim_swap": F("since", ("SIM_SWAP",), CUST),
    "f.new_device": F("last", ("DEVICE_CHANGE",), CUST, field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT, ACC, 60),
    "f.out_new_sum_90m": F("sum", TR, ACC, 90, "amount", where=new_payee),
    "f.out_sum_30m_inc": F("sum", OUT, ACC, 30, "amount", inc=True),
    "f.payers_60m": F("distinct", TR, PAYEE, 60, "account_id"),
    "f.senders_15m": F("distinct", TR, PAYEE, 15, "account_id", inc=True),
    "f.senders_to_cp_60m": F("distinct", TR, PAYEE, 60, "account_id", inc=True),
    "f.small_card_10m": F("count", CARD, CARDK, 10, where=small),
    "f.tr_max_60m": F("max", TR, ACC, 60, "amount"),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = F("count", LOGIN, CUST, n, where=failed)
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = F("count", OUT, ACC, n)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = F("sum", OUT, ACC, n, "amount")


def seconds(event):
    return datetime.fromisoformat(event["ts"]).timestamp()


def feature(name, event, history):
    d = FEATURES[name]
    key = get(event, d["key"])
    if key is None:
        return None
    now = seconds(event)

    def qualifies(e):
        return (e["type"] in d["types"] and get(e, d["key"]) == key
                and (d["where"] is None or d["where"](e)))

    past = [e for e in history if qualifies(e)]          # history is in seq order
    if d["op"] == "last":
        return get(past[-1], d["field"]) if past else None
    if d["op"] == "since":
        return int((now - seconds(past[-1])) // 60) if past else None

    found = [e for e in past if now - d["window"] * 60 <= seconds(e) <= now]
    if d["inc"] and qualifies(event):
        found.append(event)
    if d["op"] == "count":
        return len(found)
    values = [get(e, d["field"]) for e in found]
    if d["op"] == "distinct":
        return len({(type(v).__name__, str(v)) for v in values if v is not None})
    values = [v for v in values if number(v)]
    if d["op"] == "sum":
        return sum(values)
    return max(values) if values else None               # "max"


EVENT_FIELDS = """type amount account_id customer.id customer.segment customer.age_band
customer.account_age_days customer.last_active_days customer.avg_monthly_out customer.home_geo
geo device_id rail memo counterparty.account_id counterparty.bank counterparty.name
counterparty.first_seen agent_id card_id merchant.id merchant.category merchant.country
entry_mode biller_category source source_country success old_device_id new_device_id method
beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict""".split()

BUILTINS = ["account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new", "counterparty.first_seen_days",
            "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add"]


def builtin(name, event, history, balance, fraud_payees):
    """Built-in facts. Only called for money-out events."""
    amount, cust = event["amount"], event["customer"]
    if name == "account.balance":
        return balance
    if name == "txn.hour":
        return int(event["ts"][11:13])
    if name == "txn.geo_is_home":
        return None if event.get("geo") is None else event["geo"] == cust["home_geo"]
    if name == "txn.amount_pct_of_monthly_avg":
        return amount * 100 // max(1, cust["avg_monthly_out"])
    if event["type"] != "TRANSFER":
        return None
    cp = event["counterparty"]
    if name == "counterparty.is_new":
        return cp["first_seen"] is None
    if name == "counterparty.first_seen_days":
        if cp["first_seen"] is None:
            return None
        return (date.fromisoformat(event["ts"][:10]) - date.fromisoformat(cp["first_seen"])).days
    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in fraud_payees
    for e in reversed(history):                          # mins_since_beneficiary_add
        if (e["type"] == "BENEFICIARY_ADD" and e["customer"]["id"] == cust["id"]
                and e["beneficiary"]["account_id"] == cp["account_id"]):
            return int((seconds(event) - seconds(e)) // 60)
    return None
