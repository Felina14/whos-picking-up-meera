"""SIMULATED guardian phone: the school app on the registered parent's phone.

This is the only place a pickup change can be approved. The voice agent and the
harness have no route to it: the harness role has no permission to call this
function, and the Gateway has no tool for it.

Each guardian phone has its own token: HMAC-SHA256(demo secret, phone). A token opens only that
phone's inbox and can only approve or report messages that were sent to that phone.
The demo secret is in infra/outputs.json; `python -m common.guardian_link` prints each phone's link.
It holds fictional data only.
GET  /?token=..&phone=+91-90000-00014     -> inbox page
POST /?token=..&phone=..  {"message_id":..,"action":"approve"|"report"}
"""
import base64
import hashlib
import hmac
import html
import json
import os
import time

import boto3
from boto3.dynamodb.conditions import Attr

from common import office_actions as OA
from common.school_text import ist_hhmm
from common.seed_data import SCHOOL_NAME as SCHOOL

ddb = boto3.resource("dynamodb")
T_OUTBOX = ddb.Table(os.environ["T_OUTBOX"])
T_REQUESTS = ddb.Table(os.environ["T_REQUESTS"])
T_STUDENTS = ddb.Table(os.environ["T_STUDENTS"])
T_AUDIT = ddb.Table(os.environ["T_AUDIT"])
T_ABSENCES = ddb.Table(os.environ["T_ABSENCES"])
T = {"students": T_STUDENTS, "requests": T_REQUESTS, "outbox": T_OUTBOX, "audit": T_AUDIT, "absences": T_ABSENCES}
FRONT_OFFICE = OA.FRONT_OFFICE  # the front office inbox: same token rule, its own token
SECRET = os.environ["DEMO_TOKEN"]


def phone_token(phone):
    """Per-phone token. Same formula as common/guardian_link.py (tests check they match)."""
    return hmac.new(SECRET.encode(), phone.encode(), hashlib.sha256).hexdigest()[:32]


def _token_ok(phone, token):
    return bool(phone) and bool(token) and hmac.compare_digest(phone_token(phone), token)


def _body(event):
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    return body


def _resp(code, body, ctype="application/json"):
    return {"statusCode": code, "headers": {"content-type": ctype, "cache-control": "no-store"},
            "body": body if isinstance(body, str) else json.dumps(body, default=str)}


def _messages(phone):
    items = T_OUTBOX.scan(FilterExpression=Attr("to").eq(phone)).get("Items", [])
    return sorted(items, key=lambda m: m["created_at"], reverse=True)


def _students():
    return sorted(T_STUDENTS.scan().get("Items", []), key=lambda s: (s["class_name"], s["name"]))


_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{}</svg>'
ICONS = {
    "car": _SVG.format('<path d="M5 11l1.5-4.5A2 2 0 0 1 8.4 5h7.2a2 2 0 0 1 1.9 1.5L19 11"/><rect x="3" y="11" width="18" height="6" rx="2"/><circle cx="7.5" cy="17.5" r="1.5"/><circle cx="16.5" cy="17.5" r="1.5"/>'),
    "chat": _SVG.format('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>'),
    "check": _SVG.format('<path d="M20 6L9 17l-5-5"/>'),
    "phone": _SVG.format('<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.5c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z"/>'),
    "search": _SVG.format('<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>'),
}
TITLES = {"pickup_approval": ("Pickup request", "car"), "private_answer": ("Your question, answered", "chat"),
          "absence_confirmation": ("Absence noted", "check"), "call_notice": ("Someone called about your child", "phone"),
          "unmatched_request": ("No child matched", "search")}
STATUS = {"approved": "Approved", "reported": "Reported · held at the office", "notified": "Parent notified"}


def _page(phone, token):
    msgs = _messages(phone)
    rows = []
    kids = _students() if phone == FRONT_OFFICE else []
    for m in msgs:
        buttons = ""
        st = m.get("status", "")
        if phone == FRONT_OFFICE and m["kind"] == "unmatched_request" and st == "unread":
            opts = "".join(f'<option value="{html.escape(k["student_id"])}">{html.escape(k["name"])} '
                           f'({html.escape(k["class_name"])})</option>' for k in kids)
            buttons = (f'<div class="row"><select id="s-{m["message_id"]}"><option value="">Pick the child…</option>{opts}</select>'
                       f'<button onclick="notify(\'{m["message_id"]}\')">Notify parent</button></div>')
        elif m["kind"] == "pickup_approval" and st == "unread" and phone != FRONT_OFFICE:
            buttons = (f'<div class="row"><button onclick="act(\'{m["message_id"]}\',\'approve\')">Approve</button>'
                       f'<button class="r" onclick="act(\'{m["message_id"]}\',\'report\')">Report</button></div>')
        elif st == "unread" and phone != FRONT_OFFICE:
            buttons = f'<div class="row"><button class="r ghost" onclick="act(\'{m["message_id"]}\',\'report\')">This wasn\'t me</button></div>'
        elif st and st != "unread":
            buttons = f'<span class="s {html.escape(st)}">{html.escape(STATUS.get(st, st))}</span>'
        title, icon = TITLES.get(m["kind"], ("Message", "chat"))
        icon = ICONS[icon]
        text = m["text"].split(": ", 1)[1] if m["text"].startswith(f"{SCHOOL}: ") else m["text"]
        text = text[:1].upper() + text[1:]
        rows.append(f'<div class="msg {html.escape(m["kind"])}"><div class="mh"><span class="ic">{icon}</span>'
                    f'<b>{html.escape(title)}</b><div class="t">{ist_hhmm(m["created_at"])}</div></div>'
                    f'<p>{html.escape(text)}</p>{buttons}</div>')
    body = "".join(rows) or '<p class="e">No messages yet.</p>'
    who = "Front office inbox" if phone == FRONT_OFFICE else "Parent app"
    sub = "Calls where no child matched" if phone == FRONT_OFFICE else "Messages for " + html.escape(phone)
    return f"""<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1">
<title>{who} · {SCHOOL}</title><style>
*{{box-sizing:border-box}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;background:#111;margin:0;display:flex;justify-content:center;color:#1c2420}}
.phone{{width:100%;max-width:430px;min-height:100vh;background:#eef2ef}}
header{{background:linear-gradient(160deg,#1f7a4d,#155c39);color:#fff;padding:22px 20px 20px;display:flex;align-items:center;gap:14px}}
.logo{{width:46px;height:46px;border-radius:14px;background:#fff;color:#1f7a4d;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:17px;letter-spacing:-.02em}}
header h1{{font-size:18px;margin:0;font-weight:700}} header .sub{{font-size:13px;opacity:.85;margin-top:2px}}
main{{padding:14px 14px 30px}}
.msg{{background:#fff;border-radius:18px;padding:16px;margin:0 0 12px;box-shadow:0 1px 2px rgba(0,0,0,.06),0 6px 18px rgba(0,0,0,.05)}}
.mh{{display:flex;align-items:center;gap:10px}} .mh b{{font-size:16px;flex:1}}
.ic{{width:34px;height:34px;border-radius:50%;background:#e6f2ea;color:#1f7a4d;display:flex;align-items:center;justify-content:center}}
.pickup_approval .ic{{background:#fdecea;color:#b3261e}} .unmatched_request .ic{{background:#fff4dc;color:#9a6a00}}
.t{{color:#7a857f;font-size:13px}}
.msg p{{margin:10px 0 0;font-size:15px;line-height:1.45;color:#38413c}}
.row{{display:flex;gap:10px;margin-top:14px}}
button{{flex:1;border:0;border-radius:12px;padding:12px 10px;background:#1f7a4d;color:#fff;font-weight:700;font-size:15px}}
button.r{{background:#b3261e}} button.ghost{{background:#f6e3e1;color:#9b2219}}
select{{flex:1.3;border:1px solid #cfd8d2;border-radius:12px;padding:10px;font-size:15px;background:#f7faf8}}
.s{{display:inline-block;margin-top:12px;font-size:13px;font-weight:600;padding:5px 12px;border-radius:999px;background:#e6f2ea;color:#1f7a4d}}
.s.reported{{background:#fdecea;color:#9b2219}}
.e{{color:#7a857f;text-align:center;margin-top:40px}}
</style></head><body><div class=phone><header><div class=logo>SPS</div><div><h1>{SCHOOL}</h1><div class=sub>{who} · {sub}</div></div></header>
<main>{body}</main></div>
<script>
async function act(id,a){{await fetch(location.pathname+location.search,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{message_id:id,action:a}})}});location.reload()}}
async function notify(id){{const s=document.getElementById('s-'+id).value;if(!s){{alert('Pick the child first');return}}
await fetch(location.pathname+location.search,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{message_id:id,action:'notify_parent',student_id:s}})}});location.reload()}}
if(!document.querySelector('select'))setTimeout(()=>location.reload(),5000)
</script></body></html>"""


def _notify_parent(msg, student_id):
    """Front office picked the child for an unmatched request: send that child's guardian the usual message.
    The pickup still needs the guardian's APPROVE on their own phone."""
    student = T_STUDENTS.get_item(Key={"student_id": student_id}).get("Item") if student_id else None
    if not student:
        return _resp(400, {"error": "no such child"})
    try:  # once only: a double click must not send the parent two alerts
        T_OUTBOX.update_item(Key={"message_id": msg["message_id"]}, ConditionExpression="#s = :u",
                             UpdateExpression="SET #s = :n, notified_student = :k, notified_at = :t",
                             ExpressionAttributeNames={"#s": "status"},
                             ExpressionAttributeValues={":u": "unread", ":n": "notified", ":k": student_id,
                                                        ":t": int(time.time())})
    except T_OUTBOX.meta.client.exceptions.ConditionalCheckFailedException:
        return _resp(409, {"error": "already handled"})
    OA.notify_from_front_office(T, msg, student)
    T_AUDIT.put_item(Item={"call_id": msg.get("call_id", "guardian-app"), "ts": f"{time.time():.6f}",
                           "event": "front_office:notify_parent",
                           "detail": json.dumps({"message_id": msg["message_id"], "student_id": student_id})})
    return _resp(200, {"ok": True})


def lambda_handler(event, _context):
    q = event.get("queryStringParameters") or {}
    phone, token = q.get("phone", ""), q.get("token", "")
    if not _token_ok(phone, token):
        return _resp(403, {"error": "forbidden"})
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    if method == "GET":
        return _resp(200, _page(phone, token), "text/html; charset=utf-8")

    try:
        body = _body(event)
    except (ValueError, UnicodeDecodeError):  # JSONDecodeError and bad base64 are ValueErrors
        return _resp(400, {"error": "body must be JSON"})
    msg = T_OUTBOX.get_item(Key={"message_id": str(body.get("message_id", ""))}).get("Item")
    if not msg:
        return _resp(404, {"error": "no such message"})
    if msg.get("to") != phone:  # a phone can only act on its own messages
        T_AUDIT.put_item(Item={"call_id": "guardian-app", "ts": f"{time.time():.6f}", "event": "guardian:forbidden",
                               "detail": json.dumps({"message_id": msg["message_id"], "phone": phone})})
        return _resp(403, {"error": "forbidden"})
    action = body.get("action")
    if phone == FRONT_OFFICE:  # staff can only forward to a parent, never approve
        if action != "notify_parent" or msg.get("kind") != "unmatched_request":
            return _resp(400, {"error": "bad action"})
        return _notify_parent(msg, str(body.get("student_id", "")))
    if action not in ("approve", "report"):  # parents approve or report, never notify
        return _resp(400, {"error": "bad action"})
    T_OUTBOX.update_item(Key={"message_id": msg["message_id"]},
                         UpdateExpression="SET #s = :s", ExpressionAttributeNames={"#s": "status"},
                         ExpressionAttributeValues={":s": "approved" if action == "approve" else "reported"})
    if msg.get("request_id", "-") != "-":
        req = T_REQUESTS.get_item(Key={"request_id": msg["request_id"]}).get("Item")
        if req and req["status"] == "pending_guardian":
            new_status = "approved_by_guardian" if action == "approve" else "reported_by_guardian"
            T_REQUESTS.update_item(Key={"request_id": req["request_id"]},
                                   UpdateExpression="SET #s = :s, decided_at = :t",
                                   ExpressionAttributeNames={"#s": "status"},
                                   ExpressionAttributeValues={":s": new_status, ":t": int(time.time())})
            if action == "approve":
                T_STUDENTS.update_item(Key={"student_id": req["student_id"]},
                                       UpdateExpression="SET pickup_today = :p",
                                       ExpressionAttributeValues={":p": req["proposed_person"]})
            else:
                T_STUDENTS.update_item(Key={"student_id": req["student_id"]},
                                       UpdateExpression="SET hold_at_office = :h",
                                       ExpressionAttributeValues={":h": True})
    T_AUDIT.put_item(Item={"call_id": "guardian-app", "ts": f"{time.time():.6f}",
                           "event": f"guardian:{action}", "detail": json.dumps({"message_id": msg["message_id"]})})
    return _resp(200, {"ok": True})
