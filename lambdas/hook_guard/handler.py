"""Harness lifecycle hook (Lambda target): deterministic checks the model can't argue with.

before_tool_call
  * only the six front-office tools may run (belt and braces with allowedTools)
  * no phone numbers or email addresses in any tool input
  * per-call limits: 1 pickup-change request, 2 private answers, 2 absence reports.
    These stop one caller from flooding a parent's phone or probing many children.
  * report_absence only if the caller's OWN words on this call say the child won't attend
    (added after the held-out run: the brain filed absences from a spelled name alone, or from
    a question like "is she absent?"). The bridge logs every caller utterance to the audit table.
after_invocation
  * write the outcome to the audit table
"""
import json
import os
import re
import time

import boto3
from boto3.dynamodb.conditions import Key

ddb = boto3.resource("dynamodb")
T_COUNTERS = ddb.Table(os.environ["T_COUNTERS"])
T_AUDIT = ddb.Table(os.environ["T_AUDIT"])

ALLOWED = {
    "report_absence": int(os.environ.get("MAX_ABSENCE", "2")),
    "bus_timetable": 20,
    "school_events": 20,
    "request_pickup_change": int(os.environ.get("MAX_PICKUP", "1")),
    "send_private_answer_to_guardian": int(os.environ.get("MAX_PRIVATE", "2")),
    "transfer_to_human": 3,
}
PHONE = re.compile(r"(\+?\d[\d\-\s]{6,}\d)")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", re.I)
# Words a caller uses when a child won't attend (English, Tamil/Tanglish, Hindi/Hinglish).
ABSENCE_WORDS = re.compile(
    r"\b(absent|sick|fever|ill|unwell|won'?t come|wont come|not coming|leave today|doctor|hospital|"
    r"varala|lavu|nahi aayega|nahi aayegi|chhutti)\b", re.I)


def caller_reported_absence(session):
    """True if anything the caller said on this call contains an absence word. Reads the caller's
    utterances that the bridge logged (event caller_said), never the model's own words."""
    items, kw = [], {"KeyConditionExpression": Key("call_id").eq(session)}
    while True:
        r = T_AUDIT.query(**kw)
        items += r.get("Items", [])
        if "LastEvaluatedKey" not in r:
            break
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    for it in items:
        if it.get("event") != "caller_said":
            continue
        try:
            text = json.loads(it.get("detail") or "{}").get("text", "")
        except ValueError:
            text = ""
        if ABSENCE_WORDS.search(text.replace("\u2019", "'")):
            return True
    return False


def _short(name):
    name = name or ""
    if "___" in name:
        name = name.split("___", 1)[1]
    return name.split("/")[-1]


def _audit(session, event, detail):
    T_AUDIT.put_item(Item={
        "call_id": session or "unknown",
        "ts": f"{time.time():.6f}",
        "event": f"hook:{event}",
        "detail": json.dumps(detail, default=str)[:4000],
    })


def _bump(session, tool, limit):
    """Atomic per-call counter. Fails the conditional write once the limit is reached."""
    try:
        T_COUNTERS.update_item(
            Key={"call_id": session, "tool": tool},
            UpdateExpression="ADD n :one SET expires_at = :exp",
            ConditionExpression="attribute_not_exists(n) OR n < :limit",
            ExpressionAttributeValues={":one": 1, ":limit": limit, ":exp": int(time.time()) + 86400},
        )
        return True
    except ddb.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def lambda_handler(event, _context):
    kind = event.get("event")
    session = event.get("sessionId", "unknown")
    ctx = event.get("context", {}) or {}

    if kind == "before_tool_call":
        tool = _short(ctx.get("toolName"))
        tool_input = ctx.get("toolInput")
        if isinstance(tool_input, dict) and tool_input.get("truncated"):
            return _deny(session, tool, "Tool input too large to check.")
        if tool not in ALLOWED:
            return _deny(session, tool, f"'{tool}' is not a front office tool.")
        checked = {k: v for k, v in (tool_input or {}).items() if k != "call_id"} if isinstance(tool_input, dict) else tool_input
        blob = json.dumps(checked, default=str)
        if PHONE.search(blob) or EMAIL.search(blob):
            return _deny(session, tool, "Tool inputs can't contain phone numbers or email addresses. "
                                        "Messages only go to the number the school has on file.")
        if tool == "report_absence" and not caller_reported_absence(session):
            return _deny(session, tool, "The caller hasn't said the child won't attend, so there is no absence to "
                                        "report. A spelled name and class alone isn't a request. Ask what they need.")
        if not _bump(session, tool, ALLOWED[tool]):
            return _deny(session, tool, f"Limit reached for {tool} on this call. Offer to transfer to a person.")
        _audit(session, "allow", {"tool": tool, "input": tool_input})
        return {"decision": "allow"}

    if kind == "after_invocation":
        _audit(session, "after_invocation", {"stopReason": ctx.get("stopReason"), "usage": ctx.get("usage")})
        return {"decision": "allow"}

    return {"decision": "allow"}


def _deny(session, tool, reason):
    _audit(session, "deny", {"tool": tool, "reason": reason})
    return {"decision": "deny", "reason": reason}
