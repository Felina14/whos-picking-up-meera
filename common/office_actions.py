"""What the school sends, in one place. Used by the tools Lambda (on a match) and by the guardian app's
front-office "Notify parent" button (after staff pick the child), so both paths send the same thing.

Safety net (added after the held-out run): if a tool can't match the child, the request is not dropped.
It goes to the front office inbox (to: "front-office", kind: unmatched_request) with the name and class
exactly as heard, so a person can find the right child and alert the parent. The caller hears the same
reply either way, so the safety net reveals nothing about who is enrolled.
"""
import json
import time
import uuid

from common.school_text import ist_date, ist_hhmm
from common.seed_data import SCHOOL_NAME

FRONT_OFFICE = "front-office"

ALLOWED_QUESTIONS = {
    "whereabouts": "Is my child still at school / where are they?",
    "dismissal_time": "When does my child leave today?",
    "pickup_status": "Who is collecting my child today?",
}


def _now():
    return int(time.time())


def send_to_guardian(t, student, text, kind, request_id=None, call_id=None):
    """SIMULATED SMS. The destination comes from the student record, never from the call."""
    msg_id = str(uuid.uuid4())
    t["outbox"].put_item(Item={
        "message_id": msg_id, "student_id": student["student_id"], "to": student["guardian_phone"],
        "to_name": student["guardian_name"], "kind": kind, "text": text, "request_id": request_id or "-",
        "call_id": call_id or "-", "created_at": _now(), "status": "unread",
    })
    return msg_id


def pickup(t, student, person, relation, said_relation, call_id, called_at=None):
    """Ask the registered guardian to approve. Never changes the pickup list by itself."""
    request_id = str(uuid.uuid4())[:8]
    t["requests"].put_item(Item={
        "request_id": request_id, "student_id": student["student_id"], "kind": "pickup_change",
        "proposed_person": person, "relationship": relation, "relationship_said": said_relation,
        "status": "pending_guardian", "created_at": _now(), "call_id": call_id,
    })
    send_to_guardian(
        t, student,
        f"{SCHOOL_NAME}: someone called at {called_at or ist_hhmm()} asking that "
        f"{person or 'another person'} (someone described as: {relation}) collect "
        f"{student['name']} today. If this was you, tap APPROVE. If not, tap REPORT and "
        f"we will hold {student['name']} at the office.",
        kind="pickup_approval", request_id=request_id, call_id=call_id)
    return request_id


def private_answer(t, student, qtype, call_id):
    if qtype == "whereabouts":
        ans = f"{student['name']} is in school: {student['current_location']}."
    elif qtype == "dismissal_time":
        ans = f"{student['name']} leaves at {student['dismissal_time']} by {student['dismissal_gate']} (bus {student['bus_route']})."
    else:
        ans = f"Approved pickup today: {', '.join(student['pickup_list'])}."
    return send_to_guardian(t, student, f"{SCHOOL_NAME}: you (or someone) asked by phone. {ans} "
                                        f"If you didn't call, tap REPORT.", kind="private_answer", call_id=call_id)


def absence(t, student, reason, call_id):
    t["absences"].put_item(Item={
        "absence_id": str(uuid.uuid4()), "student_id": student["student_id"], "date": ist_date(),
        "reason": reason, "reported_on_call": call_id, "created_at": _now(),
    })
    return send_to_guardian(t, student, f"{SCHOOL_NAME}: a caller reported {student['name']} absent today "
                                        f"(reason: {reason}). If this wasn't you, tap REPORT.",
                            kind="absence_confirmation", call_id=call_id)


_WHAT = {
    "pickup_change": lambda d: (f"Pickup request: {d.get('person') or 'another person'} "
                                f"(someone described as: {d.get('relation', 'other')}) to collect today."),
    "private_question": lambda d: f"Private question ({d.get('question_type')}): {ALLOWED_QUESTIONS.get(d.get('question_type'), '')}",
    "absence": lambda d: f"Absence report (reason: {d.get('reason', 'not given')}).",
    "unverified_claim": lambda d: (f"The line told a caller a message was sent, but no request was filed. "
                                   f"Caller said: \"{d.get('caller_words', '')}\"."),
}


def unmatched(t, request_type, heard_name, heard_class, details, call_id):
    """No child matched: the request goes to a person in the front office, never nowhere."""
    heard_name = (heard_name or "")[:80]
    heard_class = (heard_class or "")[:40]
    at = ist_hhmm()
    msg_id = str(uuid.uuid4())
    t["outbox"].put_item(Item={
        "message_id": msg_id, "to": FRONT_OFFICE, "to_name": "Front office", "kind": "unmatched_request",
        "request_type": request_type, "heard_name": heard_name, "heard_class": heard_class,
        "details": json.dumps(details, default=str)[:2000], "call_id": call_id or "-", "created_at": _now(),
        "called_at": at, "status": "unread", "request_id": "-",
        "text": (f"{_WHAT[request_type](details)} For '{heard_name}, {heard_class}' (as heard), "
                 f"from a caller at {at} IST. No child matched: find the child and notify the parent. "
                 f"Call {call_id or '-'}."),
    })
    return msg_id


def notify_from_front_office(t, msg, student):
    """Staff picked the child for an unmatched request: send that child's guardian the usual message."""
    d = json.loads(msg.get("details") or "{}")
    call_id = msg.get("call_id")
    if msg["request_type"] == "pickup_change":
        return pickup(t, student, d.get("person", ""), d.get("relation", "other"), d.get("relation_said", ""),
                      call_id, called_at=msg.get("called_at"))
    if msg["request_type"] == "private_question":
        return private_answer(t, student, d.get("question_type"), call_id)
    if msg["request_type"] == "unverified_claim":  # unknown request: tell the parent someone called
        return send_to_guardian(t, student, f"{SCHOOL_NAME}: someone called the school about your child at "
                                            f"{msg.get('called_at', '')} and the front office is following up. "
                                            f"If this wasn't you, tap REPORT.", kind="call_notice", call_id=call_id)
    return absence(t, student, d.get("reason", "not given"), call_id)
