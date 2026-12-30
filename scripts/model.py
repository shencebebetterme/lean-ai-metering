"""Translate bounded numeric evidence to Lean and independently calculate the report."""

from collections import Counter
from verify import array, fields, integer, require


SCHEMA = "ai-metering-v1"
MAX_ROWS = 64
MAX_COUNT = 2**31 - 1
MAX_RATE = 10**9


def check_usage(u):
    fields(u, "prompt_tokens", "completion_tokens", "total_tokens", "prompt_tokens_details")
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        integer(u[key], high=MAX_COUNT)
    integer(fields(u["prompt_tokens_details"], "cached_tokens")["cached_tokens"], high=MAX_COUNT)


def validate(data):
    fields(data, "schema", "provider", "retail", "attempts", "statement", "ledger")
    require(data["schema"] == SCHEMA, "expected " + SCHEMA)
    for key in ("provider", "retail"):
        rate = fields(data[key], "input", "cached", "output")
        for value in rate.values():
            integer(value, high=MAX_RATE)
    for a in array(data["attempts"], 1, MAX_ROWS):
        fields(a, "id", "request", "tenant", "stop", "delivered", "usage")
        for key in ("id", "request", "tenant"):
            integer(a[key])
        for key in ("stop", "delivered"):
            require(type(a[key]) is bool, "expected boolean " + key)
        if a["usage"] is not None:
            check_usage(a["usage"])
    for e in array(data["statement"], maximum=MAX_ROWS):
        fields(e, "attempt", "usage", "amount")
        integer(e["attempt"])
        check_usage(e["usage"])
        integer(e["amount"])
    for c in array(data["ledger"], maximum=MAX_ROWS):
        fields(c, "request", "tenant", "attempt", "amount")
        for value in c.values():
            integer(value)
    return data


def cached(u):
    return u["prompt_tokens_details"]["cached_tokens"]


def coherent(u):
    return (cached(u) <= u["prompt_tokens"]
            and u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"])


def price(r, u):
    # Price the entire prompt, then replace the cached part at its own rate.
    return (u["prompt_tokens"] * r["input"] + cached(u) * (r["cached"] - r["input"])
            + u["completion_tokens"] * r["output"])


def key(c):
    return c["request"], c["tenant"], c["attempt"], c["amount"]


def excess(actual, target):
    actual_counts, target_counts = map(lambda rows: Counter(map(key, rows)), (actual, target))
    return [row for row in actual if actual_counts[key(row)] > target_counts[key(row)]]


def conflict(attempts):
    for i, a in enumerate(attempts):
        for j in range(i + 1, len(attempts)):
            b = attempts[j]
            if a["id"] == b["id"]:
                rule = "duplicateAttempt"
            elif a["request"] == b["request"] and a["tenant"] != b["tenant"]:
                rule = "tenantChange"
            elif a["request"] == b["request"] and a["delivered"]:
                rule = "retryAfterDelivery"
            else:
                continue
            return dict(earlierIndex=i, laterIndex=j, earlierAttempt=a["id"], laterAttempt=b["id"], rule=rule)
    raise ValueError("no witness for invalid attempt history")


def diagnose(data):
    attempts, statement, ledger = data["attempts"], data["statement"], data["ledger"]
    ordered = True
    ids, tenants, delivered, bills = set(), {}, set(), []
    invalid = []
    for a in attempts:
        i, k, owner, u = a["id"], a["request"], a["tenant"], a["usage"]
        if i in ids or k in delivered or tenants.setdefault(k, owner) != owner:
            ordered = False
        ids.add(i)
        if ((u is not None and not coherent(u))
                or (a["delivered"] and (not a["stop"] or u is None))):
            invalid.append(i)
        if a["delivered"]:
            delivered.add(k)
            if u is not None:
                bills.append(dict(request=k, tenant=owner, attempt=i, amount=price(data["retail"], u)))
    expenses, bad = set(), []
    for e in statement:
        i, u = e["attempt"], e["usage"]
        if (not coherent(u) or e["amount"] != price(data["provider"], u)
                or not any(a["id"] == i and a["usage"] in (None, u) for a in attempts)):
            bad.append(i)
        expenses.add(i)
    unique = len(expenses) == len(statement)
    pending = [a["id"] for a in attempts if a["id"] not in expenses]
    # Do not quote a customer price from inconsistent delivery evidence.
    priced = ordered and not invalid
    unexpected = excess(ledger, bills) if priced else None
    missing = excess(bills, ledger) if priced else None
    shifted = None
    if priced:
        totals = Counter()
        due = Counter()
        for c in ledger:
            totals[c["tenant"]] += c["amount"]
        for c in bills:
            due[c["tenant"]] += c["amount"]
        owners = dict.fromkeys(row["tenant"] for row in attempts + ledger)
        shifted = [dict(tenant=tenant, posted=totals[tenant], due=due[tenant])
                   for tenant in owners if totals[tenant] != due[tenant]]
    consistent = priced and unique and not (bad or unexpected or missing)
    status = "mismatch" if not consistent else "pending" if pending else "closed"
    details = {}
    if not ordered:
        details["conflict"] = conflict(attempts)
    if not unique:
        counts = Counter(e["attempt"] for e in statement)
        details["duplicateExpenses"] = [i for i, count in counts.items() if count > 1]
    return dict(accepted=status == "closed", status=status, **details,
                attempts=len(attempts), ordered=ordered, uniqueExpenses=unique,
                undelivered=[a["id"] for a in attempts if not a["delivered"]],
                withoutUsage=[a["id"] for a in attempts if a["usage"] is None],
                pending=pending, badAttempts=invalid, badExpenses=bad,
                providerObservedNanoUSD=sum(e["amount"] for e in statement),
                retailPostedNanoUSD=sum(c["amount"] for c in ledger),
                retailDueNanoUSD=sum(c["amount"] for c in bills) if priced else None,
                unexpected=unexpected, missing=missing, shifted=shifted)


def boolean(b):
    return "true" if b else "false"


def seq(xs, render=str):
    return "[" + ", ".join(map(render, xs)) + "]"


def tuple_lit(*xs):
    return "⟨" + ", ".join(map(str, xs)) + "⟩"


def usage(u):
    return tuple_lit(u["prompt_tokens"], cached(u), u["completion_tokens"], u["total_tokens"])


def attempt(a):
    u = "none" if a["usage"] is None else "some " + usage(a["usage"])
    return tuple_lit(a["id"], a["request"], a["tenant"], boolean(a["stop"]), boolean(a["delivered"]), u)


def expense(e):
    return tuple_lit(e["attempt"], usage(e["usage"]), e["amount"])


def charge(c):
    return tuple_lit(*key(c))


def subtotal(row):
    return f'({row["tenant"]}, {row["posted"]}, {row["due"]})'


def rate(r):
    return tuple_lit(r["input"], r["cached"], r["output"])


def literal(data):
    # Only bounded integer literals, booleans and fixed Lean constructors reach the source.
    validate(data)
    return f"""def sample : AIMetering.Trace where
  provider := {rate(data["provider"])}
  retail := {rate(data["retail"])}
  attempts := {seq(data["attempts"], attempt)}
  statement := {seq(data["statement"], expense)}
  ledger := {seq(data["ledger"], charge)}
"""


POSITIVE = """
theorem checked : AIMetering.check sample = true := by decide +kernel
theorem result : AIMetering.Valid sample := AIMetering.sound checked
"""

NEGATIVE = """
theorem rejected : AIMetering.check sample = false := by decide +kernel
theorem refuted : ¬ AIMetering.Valid sample := by
  intro h
  have hi := AIMetering.complete h
  rw [rejected] at hi
  contradiction
"""

PENDING = """
theorem partialMatch : AIMetering.Consistent sample :=
  AIMetering.compatible_iff.mp (by decide +kernel)

theorem awaiting : sample.pending ≠ [] := by decide +kernel
"""

MISMATCH = """
theorem conflict : ¬ AIMetering.Consistent sample := by
  intro h
  have agree := AIMetering.compatible_iff.mpr h
  have disagree : AIMetering.compatible sample = false := by decide +kernel
  rw [disagree] at agree
  contradiction
"""


def issue(data):
    sample = literal(data)
    r = diagnose(data)
    body = f"""import AIMetering

set_option maxRecDepth 65536
set_option maxHeartbeats 20000000
namespace Replay

{sample}
theorem evidence :
    sample.attempts.length = {r["attempts"]} ∧
    decide (sample.attempts.Pairwise AIMetering.Follows) = {boolean(r["ordered"])} ∧
    decide (sample.statement.map AIMetering.Expense.attempt).Nodup = {boolean(r["uniqueExpenses"])} ∧
    (sample.attempts.filter (fun a => !a.delivered)).map AIMetering.Attempt.id = {seq(r["undelivered"])} ∧
    (sample.attempts.filter (fun a => a.usage.isNone)).map AIMetering.Attempt.id = {seq(r["withoutUsage"])} ∧
    sample.pending = {seq(r["pending"])} ∧
    sample.badAttempts = {seq(r["badAttempts"])} ∧
    sample.badExpenses = {seq(r["badExpenses"])} ∧
    sample.observedTotal = {r["providerObservedNanoUSD"]} ∧
    sample.posted = {r["retailPostedNanoUSD"]} := by decide +kernel
"""
    if "conflict" in r:
        pair = r["conflict"]
        i, j = pair["earlierIndex"], pair["laterIndex"]
        reason = {
            "duplicateAttempt": "earlier.id = later.id",
            "tenantChange": "earlier.request = later.request ∧ earlier.tenant ≠ later.tenant",
            "retryAfterDelivery": "earlier.request = later.request ∧ earlier.delivered = true",
        }[pair["rule"]]
        body += f"""
def earlier := sample.attempts[{i}]'(by decide +kernel)
def later := sample.attempts[{j}]'(by decide +kernel)
theorem orderConflict :
    {i} < {j} ∧ earlier.id = {pair["earlierAttempt"]} ∧ later.id = {pair["laterAttempt"]} ∧
    ¬ AIMetering.Follows earlier later ∧ {reason} := by decide +kernel
"""
    if "duplicateExpenses" in r:
        body += f"""
theorem duplicateExpenses :
    let ids := sample.statement.map AIMetering.Expense.attempt
    ids.eraseDups.filter (fun id => decide (1 < ids.count id)) = {seq(r["duplicateExpenses"])} :=
  by decide +kernel
"""
    if r["retailDueNanoUSD"] is not None:
        body += f"""
theorem debits :
    sample.due = {r["retailDueNanoUSD"]} ∧
    sample.shifted = {seq(r["shifted"], subtotal)} ∧
    AIMetering.excess sample.ledger sample.expected = {seq(r["unexpected"], charge)} ∧
    AIMetering.excess sample.expected sample.ledger = {seq(r["missing"], charge)} := by decide +kernel
"""
    if r["accepted"]:
        body += POSITIVE
    else:
        body += NEGATIVE + (PENDING if r["status"] == "pending" else MISMATCH)
    return r, body + "\nend Replay\n"
