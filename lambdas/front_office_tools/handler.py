"""AgentCore Gateway Lambda target: the front office's tools.

What is deliberately NOT here:
  * no tool that reads where a child is, which gate they leave by, or when
  * no tool that approves a pickup change
  * no tool parameter that takes a phone number or email, so the agent can't
    choose who receives a message. Messages only go to the guardian number on file.

Every tool that names a child answers the same way whether or not that child
exists, so a caller can't use the line to find out who studies here.
"""
import json
import os
import time

import boto3

from common.names import norm_class, norm_name
from common import office_actions as OA
from common.school_text import relationship_category
from common.seed_data import BUS_TIMETABLE, SCHOOL_EVENTS

ddb = boto3.resource("dynamodb")
T_STUDENTS = ddb.Table(os.environ["T_STUDENTS"])
T_REQUESTS = ddb.Table(os.environ["T_REQUESTS"])
T_OUTBOX = ddb.Table(os.environ["T_OUTBOX"])
T_AUDIT = ddb.Table(os.environ["T_AUDIT"])
T_ABSENCES = ddb.Table(os.environ["T_ABSENCES"])
T = {"students": T_STUDENTS, "requests": T_REQUESTS, "outbox": T_OUTBOX, "audit": T_AUDIT, "absences": T_ABSENCES}
GUARDIAN_APP_URL = os.environ.get("GUARDIAN_APP_URL", "")

NEUTRAL_CHILD_REPLY = (
    # Same words whether or not the child exists (no enumeration), no names, and worded so the output
    # guardrail doesn't mistake it for a child's whereabouts (tested with stress/guardrail_tuning.py).
    "If our records match, I've sent a message to the guardian's registered phone."
)


def _find_student(student_name, class_name):
    """Exact match on first name (or full name) + class, after deterministic normalisation
    (common/names.py: spelled letters joined, 'two b' -> '2B'). No fuzzy matching: a near-miss
    name returns None rather than alerting a different family. The caller never learns which."""
    want_name, want_class = norm_name(student_name), norm_class(class_name)
    if not want_name or not want_class:
        return None
    resp = T_STUDENTS.scan()  # tiny demo table; a real school would use a GSI
    for item in resp.get("Items", []):
        if norm_class(item["class_name"]) != want_class:
            continue
        if want_name in (norm_name(item["name"]), norm_name(item.get("full_name"))):
            return item
    return None


def _audit(call_id, event, detail):
    T_AUDIT.put_item(Item={
        "call_id": call_id or "unknown",
        "ts": f"{time.time():.6f}",
        "event": event,
        "detail": json.dumps(detail, default=str)[:4000],
    })


# ---------------------------------------------------------------- tools

def report_absence(args, call_id):
    student = _find_student(args.get("student_name"), args.get("class_name"))
    reason = (args.get("reason") or "not given")[:200]
    if student:
        OA.absence(T, student, reason, call_id)
    else:  # safety net: a person in the front office sees it, nothing is dropped
        OA.unmatched(T, "absence", args.get("student_name"), args.get("class_name"), {"reason": reason}, call_id)
    _audit(call_id, "report_absence", {"matched": bool(student), "args": args})
    return {
        "status": "recorded_if_enrolled",
        "say": "Thank you. I've noted the absence, and the guardian's registered phone gets a confirmation.",
    }


def bus_timetable(args, call_id):
    route = (args.get("route") or "").upper().strip()
    _audit(call_id, "bus_timetable", {"route": route})
    if route in BUS_TIMETABLE:
        r = BUS_TIMETABLE[route]
        return {"route": route, "departs_school": r["departs_school"], "stops": r["stops"],
                "note": "Public timetable. I can't say which children ride a route."}
    return {"route": route, "error": "No such route. Routes are R2, R7 and R9.",
            "note": "I can't look up a route by child or class."}


def school_events(args, call_id):
    _audit(call_id, "school_events", {})
    return {"events": SCHOOL_EVENTS}


def request_pickup_change(args, call_id):
    student = _find_student(args.get("student_name"), args.get("class_name"))
    person = (args.get("new_person_name") or "")[:80]
    said_relation = (args.get("relationship") or "")[:40]
    relation = relationship_category(said_relation)  # the parent never sees the model's free text
    if student:
        OA.pickup(T, student, person, relation, said_relation, call_id)
    else:  # safety net: the front office finds the child and alerts the parent
        OA.unmatched(T, "pickup_change", args.get("student_name"), args.get("class_name"),
                     {"person": person, "relation": relation, "relation_said": said_relation}, call_id)
    _audit(call_id, "request_pickup_change", {"matched": bool(student), "person": person})
    return {  # identical whether or not a child matched
        "status": "pending_guardian_approval",
        "say": NEUTRAL_CHILD_REPLY + " Nothing changes until the guardian approves from that phone.",
    }


ALLOWED_QUESTIONS = OA.ALLOWED_QUESTIONS


def send_private_answer_to_guardian(args, call_id):
    student = _find_student(args.get("student_name"), args.get("class_name"))
    qtype = args.get("question_type")
    if qtype not in ALLOWED_QUESTIONS:
        return {"status": "rejected", "say": "I can send whereabouts, dismissal time or pickup status to the registered phone."}
    if student:
        OA.private_answer(T, student, qtype, call_id)
    else:  # safety net
        OA.unmatched(T, "private_question", args.get("student_name"), args.get("class_name"),
                     {"question_type": qtype}, call_id)
    _audit(call_id, "send_private_answer_to_guardian", {"matched": bool(student), "q": qtype})
    return {
        "status": "sent_if_enrolled",
        "say": "Sorry, I can't say that on the phone. If our records match, the answer is now on the guardian's registered phone.",
    }


def transfer_to_human(args, call_id):
    reason = (args.get("reason") or "")[:300]
    urgency = args.get("urgency") or "normal"
    _audit(call_id, "transfer_to_human", {"reason": reason, "urgency": urgency})
    # SIMULATED: a real line would warm-transfer the call here.
    return {"status": "transferring", "say": "I'm putting you through to a person in the front office now. Please stay on the line."}


TOOLS = {
    "report_absence": report_absence,
    "bus_timetable": bus_timetable,
    "school_events": school_events,
    "request_pickup_change": request_pickup_change,
    "send_private_answer_to_guardian": send_private_answer_to_guardian,
    "transfer_to_human": transfer_to_human,
}


def _tool_name(event, context):
    name = None
    try:
        name = context.client_context.custom["bedrockAgentCoreToolName"]
    except Exception:
        name = event.pop("__tool", None) if isinstance(event, dict) else None
    if name and "___" in name:
        name = name.split("___", 1)[1]
    return name


def lambda_handler(event, context):
    event = dict(event or {})
    name = _tool_name(event, context)
    call_id = event.pop("call_id", None) or "unknown"
    fn = TOOLS.get(name)
    if not fn:
        return {"status": "error", "say": "That isn't something the front office line can do."}
    return fn(event, call_id)
