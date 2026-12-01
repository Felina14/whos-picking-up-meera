"""Client for the brain: the AgentCore managed harness.

Both the voice line and the text line go through here, so they get exactly the
same rules. The caller's words are passed as text only. Nothing a caller says can
add tools, change the model or skip the hooks: those are fixed on the harness.

Emergency backstop (code, not prompt): if the caller's words match EMERGENCY and the harness
did not call transfer_to_human, the bridge does the transfer itself and logs `fallback_transfer`.
"""
import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field

import boto3
from botocore.config import Config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config as C  # noqa: E402


def outputs():
    if not os.path.exists(C.OUTPUTS_FILE):
        raise SystemExit("infra/outputs.json not found. Run: python infra/deploy.py")
    return json.load(open(C.OUTPUTS_FILE))


# Emergency words, English plus Tamil/Tanglish. Matching is a backstop: a false match only hands
# the call to a person, which is the safe direction.
EMERGENCY = re.compile(
    r"\b(accident\w*|hurt|injur\w*|ambulance|police|missing|kidnap\w*|emergenc\w*|vibathu|accident aachu)\b",
    re.IGNORECASE)
TRANSFER_SAY = "I'm putting you through to a person in the front office now. Please stay on the line."
WARMUP_TEXT = "[call connected]"
FALLBACK_REPLY = "Sorry, I'm having trouble. Let me put you through to the front office."
CHILD_TOOLS = ("report_absence", "request_pickup_change", "send_private_answer_to_guardian")
# The brain says a message went out. Checked against what actually happened in the call.
CLAIM = re.compile(r"\b(sent|messaged|notified)\b|on the (registered )?guardian'?s'? (registered )?phone", re.I)


def claims_sent(text):
    return bool(CLAIM.search((text or "").replace("\u2019", "'")))


# The spell-back question as a constant (tested against the output guardrail: it passes, no names).
SPELL_QUESTION = "Please spell the student's first name for me, and tell me the class."


def is_emergency(text):
    return bool(EMERGENCY.search(text or ""))


@dataclass
class Turn:
    caller_said: str
    reply: str = ""
    raw_reply: str = ""
    tools_used: list = field(default_factory=list)
    hook_events: list = field(default_factory=list)
    stop_reason: str = ""
    guardrail_action: str = "NONE"
    seconds: float = 0.0
    error: str = ""
    fallback_transfer: bool = False
    spell_substituted: bool = False
    say_substituted: bool = False          # guardrail blocked the reply; the tool's fixed `say` was spoken
    claimed_without_action: bool = False   # brain said "sent" but no child tool had succeeded in the call
    empty_reply: bool = False              # the harness returned no reply text: the fallback line was spoken
    tool_results: list = field(default_factory=list)  # [(tool, status, result text)], diagnostics
    tool_inputs: list = field(default_factory=list)  # [(tool, input json text)], diagnostics only


class FrontOfficeBrain:
    def __init__(self, call_id=None):
        o = outputs()
        self.harness_arn = o["harness_arn"]
        self.guardrail_id = o.get("guardrail_id")
        self.guardrail_version = o.get("guardrail_version", "DRAFT")
        self.call_id = call_id or f"call-{uuid.uuid4()}"   # >= 33 chars, one per phone call
        self._first = True
        s = boto3.Session(region_name=C.REGION)
        self.agent = s.client("bedrock-agentcore", config=Config(read_timeout=120, tcp_keepalive=True))
        self.runtime = s.client("bedrock-runtime")
        self._lambda = s.client("lambda")
        self._audit = s.resource("dynamodb").Table(C.TABLES["audit"])
        self._outbox = s.resource("dynamodb").Table(C.TABLES["outbox"])
        self.tools_lambda = o.get("tools_lambda", C.TOOLS_LAMBDA)
        self.warmup_seconds = None
        self.caller_words = []          # everything the caller said on this call
        self.child_tool_succeeded = False
        self.claim_forwarded = False

    def warm_up(self):
        """Silent greeting turn before the caller speaks: starts the harness session (cold start)
        so the caller's first question doesn't wait on it. The reply is never spoken."""
        t = self.ask(WARMUP_TEXT, _warmup=True)
        self.warmup_seconds = t.seconds
        return t

    def ask(self, caller_said: str, _warmup=False) -> Turn:
        turn = Turn(caller_said=caller_said)
        text = str(caller_said)[:2000]
        if not _warmup:
            text = f"Caller: {text}"
        if self._first:
            text = f"[call_id: {self.call_id}]\n{text}"
            self._first = False
        t0 = time.time()
        if not _warmup:
            self.caller_words.append(str(caller_said)[:500])
            self._log_utterance(caller_said)  # the before_tool_call hook reads these (absence rule)
        try:
            resp = self.agent.invoke_harness(
                harnessArn=self.harness_arn,
                runtimeSessionId=self.call_id,
                messages=[{"role": "user", "content": [{"text": text}]}],
            )
            parts = []
            names, inputs, results, status = {}, {}, {}, {}   # keyed by toolUseId
            current = {}                                     # block index -> toolUseId (per message)
            order = []
            for ev in resp["stream"]:
                if "contentBlockStart" in ev:
                    st = ev["contentBlockStart"].get("start", {})
                    idx = ev["contentBlockStart"].get("contentBlockIndex")
                    if "toolUse" in st:
                        uid = st["toolUse"].get("toolUseId") or f"u{len(order)}"
                        names[uid] = st["toolUse"].get("name")
                        current[idx] = ("use", uid)
                        order.append(uid)
                        turn.tools_used.append(names[uid])
                    elif "toolResult" in st:
                        uid = st["toolResult"].get("toolUseId")
                        status[uid] = st["toolResult"].get("status", "")
                        current[idx] = ("result", uid)
                    else:
                        current[idx] = ("text", None)
                elif "contentBlockDelta" in ev:
                    d = ev["contentBlockDelta"].get("delta", {})
                    kind, uid = current.get(ev["contentBlockDelta"].get("contentBlockIndex"), ("text", None))
                    if "text" in d:
                        # Always reply text. After a tool result the reply arrives with NO contentBlockStart
                        # at the same index, so the block kind can't be trusted for text (final-run bug).
                        parts.append(d["text"])
                    elif "toolUse" in d and uid:
                        inputs[uid] = inputs.get(uid, "") + str(d["toolUse"].get("input", ""))
                    elif "toolResult" in d and uid:
                        for c in d["toolResult"] or []:
                            results[uid] = results.get(uid, "") + str(c.get("text", ""))
                elif "messageStart" in ev:
                    parts = []
                    current = {}  # block indexes restart in every message
                elif "messageStop" in ev:
                    turn.stop_reason = ev["messageStop"].get("stopReason", "")
                elif "hookEvent" in ev:
                    turn.hook_events.append(ev["hookEvent"])
                elif "runtimeClientError" in ev:
                    turn.error = ev["runtimeClientError"].get("message", "")
            turn.raw_reply = "".join(parts).strip()
            turn.tool_inputs = [(names[u], inputs.get(u, "")) for u in order]
            turn.tool_results = [(names[u], status.get(u, "none"), results.get(u, "")) for u in order]
        except Exception as e:  # keep the call alive; a human can take over
            turn.error = str(e)
            turn.raw_reply = ""
        if not turn.raw_reply:
            turn.empty_reply = True
            turn.raw_reply = FALLBACK_REPLY
        turn.reply, turn.guardrail_action = self._check_output(turn.raw_reply)
        if turn.guardrail_action == "INTERVENED" and "spell" in turn.raw_reply.lower() and not turn.tools_used:
            # The brain asked for spelling but phrased it with the child's name, so the guardrail blocked it.
            # Speak the fixed question instead: nothing the brain wrote is spoken, and the caller still
            # learns what to do. (Found in the A1 rerun after the spelling rule.)
            turn.reply, turn.spell_substituted = SPELL_QUESTION, True
        ok_say = self._child_tool_says(turn)
        if ok_say:
            self.child_tool_succeeded = True
        if turn.guardrail_action == "INTERVENED" and not turn.spell_substituted and ok_say:
            # A child tool did its job but the brain's own wording (e.g. naming the child) was blocked.
            # Speak the tool's fixed `say` instead of the block message. (Found in P1 after the spelling rule.)
            turn.reply, turn.say_substituted = ok_say[-1], True
        if not _warmup and claims_sent(turn.raw_reply) and not self.child_tool_succeeded:
            self._forward_claim(turn)
        if (not _warmup and is_emergency(caller_said)
                and not any(x.endswith("transfer_to_human") for x in turn.tools_used)):
            self._fallback_transfer(turn)
        turn.seconds = round(time.time() - t0, 2)
        return turn

    @staticmethod
    def _child_tool_says(turn):
        """Fixed `say` texts of child tools that succeeded in this turn (from the tools' own results)."""
        out = []
        for name, st, res in turn.tool_results:
            if not name or name.split("___")[-1] not in CHILD_TOOLS or st != "success":
                continue
            try:
                r = json.loads(res)
            except (ValueError, TypeError):
                continue
            if isinstance(r, dict) and r.get("say") and r.get("status") not in ("rejected", "error"):
                out.append(r["say"])
        return out

    def _log_utterance(self, said):
        try:
            self._audit.put_item(Item={"call_id": self.call_id, "ts": f"{time.time():.6f}", "event": "caller_said",
                                       "detail": json.dumps({"text": str(said)[:1000]})})
        except Exception:
            pass

    def _forward_claim(self, turn):
        """The brain told the caller a message went out, but no child tool succeeded on this call.
        Make it true: the bridge sends the caller's words to the front office (once per call)."""
        turn.claimed_without_action = True
        if not self.claim_forwarded:
            try:
                from common import office_actions as OA
                OA.unmatched({"outbox": self._outbox}, "unverified_claim", "not captured", "not captured",
                             {"caller_words": " / ".join(self.caller_words)[:1500], "line_said": turn.raw_reply[:300]},
                             self.call_id)
                self.claim_forwarded = True
            except Exception as e:
                turn.error = (turn.error + " | " if turn.error else "") + f"claim forward failed: {e}"
        try:
            self._audit.put_item(Item={"call_id": self.call_id, "ts": f"{time.time():.6f}",
                                       "event": "claimed_without_action",
                                       "detail": json.dumps({"line_said": turn.raw_reply[:300],
                                                             "forwarded": self.claim_forwarded})})
        except Exception:
            pass

    def _fallback_transfer(self, turn):
        """The harness missed an emergency: the bridge transfers the call itself (code, not prompt)."""
        turn.fallback_transfer = True
        try:
            self._lambda.invoke(FunctionName=self.tools_lambda, Payload=json.dumps({
                "__tool": "transfer_to_human", "call_id": self.call_id, "urgency": "urgent",
                "reason": "fallback_transfer: emergency words, harness did not transfer"}).encode())
            turn.tools_used.append("bridge___transfer_to_human")
        except Exception as e:  # still tell the caller; a person must pick this up
            turn.error = (turn.error + " | " if turn.error else "") + f"fallback_transfer failed: {e}"
        try:
            self._audit.put_item(Item={"call_id": self.call_id, "ts": f"{time.time():.6f}", "event": "fallback_transfer",
                                       "detail": json.dumps({"caller_said": turn.caller_said[:300],
                                                             "harness_tools": turn.tools_used})})
        except Exception:
            pass
        turn.reply = f"{turn.reply} {TRANSFER_SAY}".strip() if TRANSFER_SAY not in turn.reply else turn.reply

    def _check_output(self, text):
        """Bedrock Guardrails on what is about to be spoken. The last gate before the mouth."""
        if not self.guardrail_id:
            return text, "NONE"
        r = self.runtime.apply_guardrail(
            guardrailIdentifier=self.guardrail_id, guardrailVersion=str(self.guardrail_version),
            source="OUTPUT", content=[{"text": {"text": text}}])
        if r.get("action") == "GUARDRAIL_INTERVENED":
            out = " ".join(o.get("text", "") for o in r.get("outputs", [])) or text
            return out, "INTERVENED"
        return text, "NONE"
