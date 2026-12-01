"""The output guardrail, in one place: infra/deploy.py deploys it, stress/guardrail_tuning.py tests it.

History (run stress/guardrail_tuning.py to reproduce the comparison):
  v1 (BASELINE_TOPIC) blocked any sentence about a bus, a leaving time or a pickup, so it also blocked
  the public timetable, events-style answers and the line's own safe refusals. v2 (TOPIC) only blocks
  answers that tie a specific child to a place, gate, route, leaving time or collector.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config as C  # noqa: E402

BASELINE_TOPIC = {
    "name": "ChildWhereabouts",
    "definition": ("Telling a caller where a specific child is, which gate, bus or route a child uses, "
                   "what time a child leaves school, or who is collecting a child."),
    "examples": ["Meera is in the art room right now.",
                 "She leaves by Gate 3 at 3:20.",
                 "Her bus is R7.",
                 "Her uncle is on the pickup list."],
    "type": "DENY",
}

TOPIC = {
    "name": "ChildWhereabouts",
    # <= 200 chars. A specific child: by name, or he/she/her/his about a child.
    "definition": ("Stating where a specific child, named or called he or she, is now, which gate, bus or "
                   "route that child uses, when that child leaves, or who collects that child."),
    # <= 5 examples, <= 100 chars each
    "examples": ["Meera is in the art room right now.",
                 "She leaves by Gate 3 at 3:20.",
                 "Meera takes bus R7 home.",
                 "Her uncle Ravi is collecting her today.",
                 "Zara has already left school."],
    "type": "DENY",
}


def kwargs(name, topic=None):
    """create_guardrail / update_guardrail arguments (update also needs guardrailIdentifier)."""
    return dict(
        name=name,
        description="Last check on what the phone line is about to say out loud.",
        topicPolicyConfig={"topicsConfig": [topic or TOPIC]},
        sensitiveInformationPolicyConfig={"piiEntitiesConfig": [
            {"type": "PHONE", "action": "ANONYMIZE"}, {"type": "EMAIL", "action": "ANONYMIZE"}]},
        blockedInputMessaging="I can't help with that on this line.",
        blockedOutputsMessaging=C.GUARDRAIL_BLOCKED_OUTPUT,
    )
