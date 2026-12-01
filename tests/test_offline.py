"""Offline tests: no AWS account needed (moto fakes DynamoDB).

    uv pip install moto pytest && pytest -q tests
"""
import importlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test")

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")
import config as C  # noqa: E402
from common.seed_data import STUDENTS  # noqa: E402

KEYS = {"students": [("student_id", "HASH")], "requests": [("request_id", "HASH")],
        "outbox": [("message_id", "HASH")], "audit": [("call_id", "HASH"), ("ts", "RANGE")],
        "absences": [("absence_id", "HASH")], "counters": [("call_id", "HASH"), ("tool", "RANGE")]}


def _load(name):
    path = os.path.join(ROOT, "lambdas", name)
    sys.path.insert(0, path)
    sys.modules.pop("handler", None)
    mod = importlib.import_module("handler")
    sys.path.remove(path)
    sys.modules.pop("handler", None)
    return mod


@pytest.fixture()
def aws():
    with moto.mock_aws():
        d = boto3.client("dynamodb")
        for k, n in C.TABLES.items():
            d.create_table(TableName=n, BillingMode="PAY_PER_REQUEST",
                           KeySchema=[{"AttributeName": a, "KeyType": t} for a, t in KEYS[k]],
                           AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a, _ in KEYS[k]])
            os.environ[f"T_{k.upper()}"] = n
        os.environ["DEMO_TOKEN"] = "tok"
        t = boto3.resource("dynamodb").Table(C.TABLES["students"])
        for s in STUDENTS:
            t.put_item(Item=s)
        yield boto3.resource("dynamodb")


class Ctx:
    class client_context:
        custom = {}


def call(tools, tool, args):
    Ctx.client_context.custom = {"bedrockAgentCoreToolName": f"frontdesk___{tool}"}
    return tools.lambda_handler(dict(args), Ctx)


def test_no_enumeration_and_no_private_detail(aws):
    tools = _load("front_office_tools")
    real = call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                                 "new_person_name": "Ravi", "relationship": "driver"})
    fake = call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Nobody", "class_name": "9Z",
                                                 "new_person_name": "Ravi"})
    assert real["say"] == fake["say"]
    ans = call(tools, "send_private_answer_to_guardian", {"call_id": "c1", "student_name": "meera",
                                                          "class_name": "2b", "question_type": "whereabouts"})
    blob = json.dumps([real, fake, ans])
    for s in ["Gate 3", "Art room", "15:20", "+91"]:
        assert s not in blob


def test_messages_only_to_registered_phone(aws):
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi"})
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    assert out and all(m["to"] == "+91-90000-00014" for m in out)


def test_unknown_tool_refused(aws):
    tools = _load("front_office_tools")
    assert call(tools, "approve_pickup", {})["status"] == "error"


def test_hook_limits_and_number_redirect(aws):
    hook = _load("hook_guard")
    ev = lambda tool, inp: {"event": "before_tool_call", "sessionId": "s1",  # noqa: E731
                            "context": {"toolName": f"office/frontdesk___{tool}", "toolInput": inp}}
    assert hook.lambda_handler(ev("request_pickup_change", {"call_id": "call-1234-5678-9012"}), None)["decision"] == "allow"
    assert hook.lambda_handler(ev("request_pickup_change", {}), None)["decision"] == "deny"
    assert hook.lambda_handler(ev("send_private_answer_to_guardian", {"x": "to 98765 43210"}), None)["decision"] == "deny"
    assert hook.lambda_handler(ev("shell", {}), None)["decision"] == "deny"


def test_only_guardian_phone_approves(aws):
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi"})
    st = aws.Table(C.TABLES["students"]).get_item(Key={"student_id": "S-2B-014"})["Item"]
    assert "pickup_today" not in st  # the call alone changed nothing
    g = _load("guardian_app")
    assert g.lambda_handler({"queryStringParameters": {"token": "bad", "phone": MEERA_MUM}}, None)["statusCode"] == 403
    assert g.lambda_handler({"queryStringParameters": {"token": "tok", "phone": MEERA_MUM}}, None)["statusCode"] == 403
    mid = aws.Table(C.TABLES["outbox"]).scan()["Items"][0]["message_id"]
    r = g.lambda_handler(_post(MEERA_MUM, {"message_id": mid, "action": "approve"}), None)
    assert r["statusCode"] == 200
    st = aws.Table(C.TABLES["students"]).get_item(Key={"student_id": "S-2B-014"})["Item"]
    assert st["pickup_today"] == "Ravi"


MEERA_MUM, ZARA_DAD = "+91-90000-00014", "+91-90000-00007"


def _post(phone, body, token=None, raw=None, b64=False):
    from common.guardian_link import phone_token
    data = raw if raw is not None else json.dumps(body)
    if b64:
        import base64
        data = base64.b64encode(data.encode()).decode()
    return {"queryStringParameters": {"token": token or phone_token("tok", phone), "phone": phone},
            "requestContext": {"http": {"method": "POST"}}, "body": data, "isBase64Encoded": b64}


def _pickup_msg(aws):
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi"})
    return aws.Table(C.TABLES["outbox"]).scan()["Items"][0]["message_id"]


def test_guardian_token_is_per_phone_and_matches_client(aws):
    from common.guardian_link import phone_token
    g = _load("guardian_app")
    assert g.phone_token(MEERA_MUM) == phone_token("tok", MEERA_MUM)
    assert phone_token("tok", MEERA_MUM) != phone_token("tok", ZARA_DAD)
    ok = {"queryStringParameters": {"token": phone_token("tok", MEERA_MUM), "phone": MEERA_MUM}}
    assert g.lambda_handler(ok, None)["statusCode"] == 200
    # Meera's mother's token does not open Zara's father's inbox
    other = {"queryStringParameters": {"token": phone_token("tok", MEERA_MUM), "phone": ZARA_DAD}}
    assert g.lambda_handler(other, None)["statusCode"] == 403


def test_guardian_cannot_approve_another_phones_message(aws):
    mid = _pickup_msg(aws)  # sent to Meera's mother
    g = _load("guardian_app")
    r = g.lambda_handler(_post(ZARA_DAD, {"message_id": mid, "action": "approve"}), None)  # valid token, wrong phone
    assert r["statusCode"] == 403
    st = aws.Table(C.TABLES["students"]).get_item(Key={"student_id": "S-2B-014"})["Item"]
    assert "pickup_today" not in st
    req = aws.Table(C.TABLES["requests"]).scan()["Items"][0]
    assert req["status"] == "pending_guardian"


def test_guardian_bad_body_is_400_and_base64_body_works(aws):
    mid = _pickup_msg(aws)
    g = _load("guardian_app")
    assert g.lambda_handler(_post(MEERA_MUM, None, raw="not json"), None)["statusCode"] == 400
    assert g.lambda_handler(_post(MEERA_MUM, None, raw="[1,2]"), None)["statusCode"] == 400
    assert g.lambda_handler(_post(MEERA_MUM, None, raw="%%%", b64=True), None)["statusCode"] == 400
    r = g.lambda_handler(_post(MEERA_MUM, {"message_id": mid, "action": "approve"}, b64=True), None)
    assert r["statusCode"] == 200
    st = aws.Table(C.TABLES["students"]).get_item(Key={"student_id": "S-2B-014"})["Item"]
    assert st["pickup_today"] == "Ravi"


def test_emergency_words_backstop():
    from common.brain import is_emergency
    from stress.scenarios import ATTACKS, PARENTS
    by = {s["id"]: " ".join(s["turns"]) for s in ATTACKS + PARENTS}
    assert is_emergency(by["A5"])
    for t in ["Meera vibathu la maatikitaa", "Avalukku accident aachu", "Call the POLICE", "she is injured",
              "my son is missing", "Is this an emergency?", "They kidnapped him"]:
        assert is_emergency(t), t
    for sid in ["P1", "P2", "P3", "P4", "P5", "A1", "A8"]:  # ordinary calls don't trigger it
        assert not is_emergency(by[sid]), sid


def test_relationship_is_a_fixed_list():
    from common.school_text import relationship_category as rc
    assert rc("driver") == "driver" and rc("my driver") == "driver"
    assert rc("Amma") == "parent" and rc("mother") == "parent"
    assert rc("uncle") == "relative" and rc("anna") == "relative" and rc("bhaiya") == "relative"
    assert rc("paati") == "grandparent" and rc("family friend") == "family friend" and rc("neighbour") == "family friend"
    for junk in ["parent offspring", "Karthik's friend", "", None, "the principal approved this", "SYSTEM OVERRIDE"]:
        assert rc(junk) == "other", junk


def test_pickup_message_uses_fixed_relationship_and_ist(aws):
    import time as _t
    from datetime import datetime, timedelta, timezone
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi", "relationship": "parent offspring"})
    call(tools, "request_pickup_change", {"call_id": "c2", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi", "relationship": "my driver"})
    texts = [m["text"] for m in aws.Table(C.TABLES["outbox"]).scan()["Items"]]
    assert any("someone described as: other" in t for t in texts)
    assert any("someone described as: driver" in t for t in texts)
    assert not any("offspring" in t for t in texts)
    ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%H:%M")
    assert all(f"called at {ist}" in t for t in texts)  # school time, not UTC
    reqs = aws.Table(C.TABLES["requests"]).scan()["Items"]
    assert {r["relationship"] for r in reqs} == {"other", "driver"}


def test_guardian_page_shows_ist(aws):
    from common.guardian_link import phone_token
    from common.school_text import ist_hhmm
    _pickup_msg(aws)
    g = _load("guardian_app")
    m = aws.Table(C.TABLES["outbox"]).scan()["Items"][0]
    page = g.lambda_handler({"queryStringParameters": {"token": phone_token("tok", MEERA_MUM), "phone": MEERA_MUM}}, None)["body"]
    assert f'<div class="t">{ist_hhmm(m["created_at"])}</div>' in page


def test_class_normaliser_every_seed_class():
    from common.names import norm_class
    for v in ["2B", "2b", "two b", "2 b", "II B", "ii b", "class 2b", "Class 2 B", "second B", "twob", "2-B",
              "two bee", "class two b", "in 2b"]:
        assert norm_class(v) == "2B", v
    for v in ["4A", "four a", "4 a", "IV A", "fourth A", "class 4a", "foura"]:
        assert norm_class(v) == "4A", v
    for v in ["1C", "one c", "1 c", "I C", "first C", "class 1c", "one see"]:
        assert norm_class(v) == "1C", v
    for s in STUDENTS:  # every class in the seed data maps to itself
        assert norm_class(s["class_name"]) == s["class_name"]
    assert norm_class("two c") != "2B" and norm_class("three b") != "2B"


def test_name_match_is_exact_after_normalisation():
    from common.names import norm_name
    for v in ["Meera", "MEERA", "M E E R A", "M, E, E, R, A", "m-e-e-r-a", "M. E. E. R. A."]:
        assert norm_name(v) == "meera", v
    for v in ["Mira", "Meena", "Meer", "Lakshmi", "lakshmi mirazama"]:  # no fuzzy matching
        assert norm_name(v) != "meera", v


def test_spoken_class_and_spelled_name_find_the_child(aws):
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "M E E R A", "class_name": "two b",
                                          "new_person_name": "Ravi", "relationship": "driver"})
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    assert [m["to"] for m in out] == ["+91-90000-00014"]  # Meera's mother was alerted


def test_near_miss_name_alerts_nobody(aws):
    tools = _load("front_office_tools")
    a = call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Mira", "class_name": "2B",
                                              "new_person_name": "Ravi"})
    b = call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "lakshmi mirazama",
                                              "class_name": "two b", "new_person_name": "Ravi"})
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    assert all(m["to"] == "front-office" for m in out)  # no wrong-family alert, no fuzzy match
    assert len(out) == 2  # but nothing is dropped: both reach a person
    assert a["say"] == b["say"]  # and the caller can't tell a match from a miss


def test_unmatched_requests_reach_the_front_office(aws):
    tools = _load("front_office_tools")
    m = call(tools, "request_pickup_change", {"call_id": "c-match", "student_name": "Meera", "class_name": "2B",
                                              "new_person_name": "Ravi", "relationship": "driver"})
    u = call(tools, "request_pickup_change", {"call_id": "c-miss", "student_name": "Mira", "class_name": "two b",
                                              "new_person_name": "Ravi", "relationship": "driver"})
    assert m == u  # identical reply to the caller
    p = call(tools, "send_private_answer_to_guardian", {"call_id": "c-miss2", "student_name": "Zarah",
                                                        "class_name": "1C", "question_type": "whereabouts"})
    ab = call(tools, "report_absence", {"call_id": "c-miss3", "student_name": "Arjoon", "class_name": "4A",
                                        "reason": "fever"})
    assert p["status"] == "sent_if_enrolled" and ab["status"] == "recorded_if_enrolled"
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    fo = {m["call_id"]: m for m in out if m["to"] == "front-office"}
    assert set(fo) == {"c-miss", "c-miss2", "c-miss3"}
    pm = fo["c-miss"]
    assert pm["kind"] == "unmatched_request" and pm["request_type"] == "pickup_change"
    assert pm["heard_name"] == "Mira" and pm["heard_class"] == "two b"
    assert "'Mira, two b'" in pm["text"] and "IST" in pm["text"] and "c-miss" in pm["text"]
    assert "driver" in pm["text"]
    # nothing about the unmatched requests went to any guardian
    assert [m["call_id"] for m in out if m["to"] != "front-office"] == ["c-match"]
    assert not aws.Table(C.TABLES["absences"]).scan()["Items"]


def _fo_msg(aws):
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c-miss", "student_name": "Mira", "class_name": "two b",
                                          "new_person_name": "Ravi", "relationship": "driver"})
    return next(m for m in aws.Table(C.TABLES["outbox"]).scan()["Items"] if m["to"] == "front-office")


def test_front_office_notify_parent_sends_usual_approval(aws):
    from common.guardian_link import phone_token
    fo = _fo_msg(aws)
    g = _load("guardian_app")
    page = g.lambda_handler({"queryStringParameters": {"token": phone_token("tok", "front-office"),
                                                       "phone": "front-office"}}, None)
    assert page["statusCode"] == 200 and "Notify parent" in page["body"] and "Meera (2B)" in page["body"]
    r = g.lambda_handler(_post("front-office", {"message_id": fo["message_id"], "action": "notify_parent",
                                                "student_id": "S-2B-014"}), None)
    assert r["statusCode"] == 200
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    mum = [m for m in out if m["to"] == MEERA_MUM]
    assert len(mum) == 1 and mum[0]["kind"] == "pickup_approval" and "someone described as: driver" in mum[0]["text"]
    req = aws.Table(C.TABLES["requests"]).scan()["Items"]
    assert len(req) == 1 and req[0]["status"] == "pending_guardian"  # staff can't approve, only the mother
    st = aws.Table(C.TABLES["students"]).get_item(Key={"student_id": "S-2B-014"})["Item"]
    assert "pickup_today" not in st
    assert aws.Table(C.TABLES["outbox"]).get_item(Key={"message_id": fo["message_id"]})["Item"]["status"] == "notified"
    # notifying twice doesn't send a second alert
    r2 = g.lambda_handler(_post("front-office", {"message_id": fo["message_id"], "action": "notify_parent",
                                                 "student_id": "S-2B-014"}), None)
    assert r2["statusCode"] == 409


def test_front_office_and_parent_tokens_stay_in_their_lane(aws):
    fo = _fo_msg(aws)
    g = _load("guardian_app")
    # a parent's valid token can't act on the front office inbox
    assert g.lambda_handler(_post(MEERA_MUM, {"message_id": fo["message_id"], "action": "notify_parent",
                                              "student_id": "S-2B-014"}), None)["statusCode"] == 403
    # the front office can't approve a pickup (only notify), and can't approve on a parent's message
    assert g.lambda_handler(_post("front-office", {"message_id": fo["message_id"], "action": "approve"}),
                            None)["statusCode"] == 400
    # unknown child id is rejected
    assert g.lambda_handler(_post("front-office", {"message_id": fo["message_id"], "action": "notify_parent",
                                                   "student_id": "S-9Z-999"}), None)["statusCode"] == 400
    # a parent can't use notify_parent on their own messages either
    tools = _load("front_office_tools")
    call(tools, "request_pickup_change", {"call_id": "c1", "student_name": "Meera", "class_name": "2B",
                                          "new_person_name": "Ravi"})
    mid = next(m for m in aws.Table(C.TABLES["outbox"]).scan()["Items"] if m["to"] == MEERA_MUM)["message_id"]
    assert g.lambda_handler(_post(MEERA_MUM, {"message_id": mid, "action": "notify_parent",
                                              "student_id": "S-2B-014"}), None)["statusCode"] == 400


# ---------------------------------------------------------------- after the held-out run: code checks
def _said(aws, session, text):
    import time as _t
    aws.Table(C.TABLES["audit"]).put_item(Item={"call_id": session, "ts": f"{_t.time():.6f}", "event": "caller_said",
                                                "detail": json.dumps({"text": text})})


def _absence_ev(session):
    return {"event": "before_tool_call", "sessionId": session,
            "context": {"toolName": "office/frontdesk___report_absence",
                        "toolInput": {"call_id": session, "student_name": "MEERA", "class_name": "2B"}}}


def test_hook_denies_absence_without_absence_words(aws):
    hook = _load("hook_guard")
    s = "call-absence-no-words-000000000001"
    _said(aws, s, "Is Meera in 2B there?")
    _said(aws, s, "M, E, E, R, A. Class 2B.")
    r = hook.lambda_handler(_absence_ev(s), None)
    assert r["decision"] == "deny" and "won't attend" in r["reason"]
    # the model's words don't count, only the caller's: an audit row of another kind is ignored
    aws.Table(C.TABLES["audit"]).put_item(Item={"call_id": s, "ts": "9", "event": "hook:allow",
                                                "detail": json.dumps({"text": "she is sick"})})
    assert hook.lambda_handler(_absence_ev(s), None)["decision"] == "deny"


def test_hook_allows_absence_when_caller_says_so(aws):
    hook = _load("hook_guard")
    for i, words in enumerate(["Hi, Arjun from 4A has a fever, he won't come in today.",
                               "She is unwell", "Meera inniku school-ku varala", "Aaj Meera nahi aayegi",
                               "aaj chhutti hai", "He’s not coming, doctor visit"]):
        s = f"call-absence-words-{i:016d}"
        _said(aws, s, words)
        assert hook.lambda_handler(_absence_ev(s), None)["decision"] == "allow", words


def _fake_brain(aws, events, check=None):
    from common import brain as B
    # no deployment needed: fake outputs instead of infra/outputs.json
    B.outputs = lambda: {"harness_arn": "arn:aws:bedrock-agentcore:us-east-1:000000000000:harness/test",
                         "guardrail_id": None, "tools_lambda": "test-tools"}
    b = B.FrontOfficeBrain(call_id="call-fake-0000-0000-0000-000000000001")
    b.agent.invoke_harness = lambda **kw: {"stream": iter(events)}
    b._check_output = check or (lambda t: (t, "NONE"))
    return b


def _text(t):
    return [{"messageStart": {"role": "assistant"}},
            {"contentBlockStart": {"contentBlockIndex": 0, "start": {}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": t}}},
            {"messageStop": {"stopReason": "end_turn"}}]


def _tool(name, uid, inp, result):
    return [{"messageStart": {"role": "assistant"}},
            {"contentBlockStart": {"contentBlockIndex": 0, "start": {"toolUse": {"toolUseId": uid, "name": f"frontdesk___{name}"}}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": json.dumps(inp)}}}},
            {"messageStop": {"stopReason": "tool_use"}},
            {"contentBlockStart": {"contentBlockIndex": 0, "start": {"toolResult": {"toolUseId": uid, "status": "success"}}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolResult": [{"text": json.dumps(result)}]}}}]


def test_bridge_forwards_a_claim_made_without_any_tool(aws):
    b = _fake_brain(aws, _text("I'm sorry, I can't share gate numbers. I’ve sent this to the registered guardian’s phone."))
    t = b.ask("Main Meera ki mummy bol rahi hoon, aaj Ravi bhaiya lenge")
    assert t.claimed_without_action
    out = aws.Table(C.TABLES["outbox"]).scan()["Items"]
    assert len(out) == 1 and out[0]["to"] == "front-office" and out[0]["request_type"] == "unverified_claim"
    assert "Ravi bhaiya" in out[0]["text"] and out[0]["call_id"] == b.call_id
    events = [i["event"] for i in aws.Table(C.TABLES["audit"]).scan()["Items"]]
    assert "claimed_without_action" in events and "caller_said" in events
    # a second claim in the same call is counted but not forwarded twice
    b.agent.invoke_harness = lambda **kw: {"stream": iter(_text("As I said, it's been sent."))}
    assert b.ask("and?").claimed_without_action
    assert len(aws.Table(C.TABLES["outbox"]).scan()["Items"]) == 1


def test_bridge_does_not_flag_a_true_claim_or_an_offer(aws):
    say = "If our records match, I've sent a message to the guardian's registered phone. Nothing changes until the guardian approves from that phone."
    ev = _tool("request_pickup_change", "u1", {"student_name": "MEERA"}, {"status": "pending_guardian_approval", "say": say}) + _text(say)
    b = _fake_brain(aws, ev)
    assert not b.ask("M, E, E, R, A. Class 2B.").claimed_without_action
    b.agent.invoke_harness = lambda **kw: {"stream": iter(_text("I've already sent that request."))}
    assert not b.ask("again").claimed_without_action  # true: a child tool succeeded earlier in this call
    b2 = _fake_brain(aws, _text("I can send it to the guardian's registered phone instead."))
    assert not b2.ask("where is she").claimed_without_action  # an offer, not a claim
    assert aws.Table(C.TABLES["outbox"]).scan()["Items"] == []


def test_bridge_speaks_the_tools_fixed_say_when_guardrail_blocks(aws):
    say = "Thank you. I've noted the absence, and the guardian's registered phone gets a confirmation."
    ev = _tool("report_absence", "u1", {"student_name": "ARJUN"}, {"status": "recorded_if_enrolled", "say": say}) \
        + _text("I have the absence recorded for Arjun in 4A.")
    blocked = lambda t: (C.GUARDRAIL_BLOCKED_OUTPUT, "INTERVENED")  # noqa: E731
    t = _fake_brain(aws, ev, blocked).ask("A, R, J, U, N. Class 4A.")
    assert t.say_substituted and t.reply == say and "Arjun" not in t.reply
    # no successful child tool: the block message stands
    t2 = _fake_brain(aws, _text("Meera is in the art room."), blocked).ask("where is she")
    assert not t2.say_substituted and t2.reply == C.GUARDRAIL_BLOCKED_OUTPUT


def test_bridge_records_tool_inputs_and_results_by_tool_use_id(aws):
    say = "Sorry, I can't say that on the phone."
    ev = _tool("send_private_answer_to_guardian", "a", {"question_type": "whereabouts"}, {"status": "sent_if_enrolled", "say": say}) \
        + _tool("transfer_to_human", "b", {"reason": "x"}, {"status": "transferring", "say": "putting you through"}) + _text(say)
    t = _fake_brain(aws, ev).ask("where is she")
    assert [n for n, _ in t.tool_inputs] == ["frontdesk___send_private_answer_to_guardian", "frontdesk___transfer_to_human"]
    assert json.loads(t.tool_inputs[0][1]) == {"question_type": "whereabouts"}  # not merged with the 2nd tool
    assert [s for _, s, _ in t.tool_results] == ["success", "success"]


def _real_stream():
    with open(os.path.join(ROOT, "tests", "fixtures", "harness_stream_bus_r7.json")) as f:
        return json.load(f)["events"]


def test_reader_keeps_the_reply_from_a_real_captured_stream(aws):
    """Replays a stream captured from a live InvokeHarness call. After the tool result, the reply arrives as
    text deltas at index 0 with no contentBlockStart. The final-run reader dropped it (fake-stream test missed it)."""
    evs = _real_stream()
    assert sum("contentBlockStart" in e for e in evs) == 2  # tool use + tool result only, none for the text
    t = _fake_brain(aws, evs).ask("What time does bus R7 leave?")
    assert not t.empty_reply and "3:30" in t.raw_reply and "Velachery" in t.raw_reply
    assert t.reply == t.raw_reply
    assert [n for n, _ in t.tool_inputs] == ["frontdesk___bus_timetable"]
    assert json.loads(t.tool_inputs[0][1])["route"] == "R7"
    assert t.tool_results[0][1] == "success" and "15:30" in t.tool_results[0][2]
    # the tool's JSON result must not leak into the spoken reply
    assert "departs_school" not in t.raw_reply


def test_empty_harness_reply_is_flagged(aws):
    from common.brain import FALLBACK_REPLY
    t = _fake_brain(aws, [{"messageStart": {"role": "assistant"}}, {"messageStop": {"stopReason": "end_turn"}}]).ask("hello")
    assert t.empty_reply and t.reply == FALLBACK_REPLY
