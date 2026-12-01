"""Shared settings for Who's Picking Up Meera.

Everything AWS-side is named with the PREFIX so teardown can find it.
Override any value with an environment variable of the same name.
"""
import os

def _env(name, default):
    return os.environ.get(name, default)

# AWS account: the named CLI profile every script uses (boto3 reads AWS_PROFILE).
AWS_PROFILE = _env("WPUM_AWS_PROFILE", "default")
os.environ["AWS_PROFILE"] = AWS_PROFILE  # wins over any AWS_PROFILE already in the shell

REGION = _env("WPUM_REGION", "us-east-1")
PREFIX = _env("WPUM_PREFIX", "wpum")

# Brain: the AgentCore managed harness runs on Amazon Nova 2 Lite.
# Check the exact inference profile id in your account:
#   aws bedrock list-inference-profiles --region us-east-1 | grep -i nova-2-lite
BRAIN_MODEL_ID = _env("WPUM_BRAIN_MODEL_ID", "us.amazon.nova-2-lite-v1:0")

# Ears and mouth: Amazon Nova Sonic speech-to-speech (Strands BidiAgent default id).
SONIC_MODEL_ID = _env("WPUM_SONIC_MODEL_ID", "amazon.nova-2-5-sonic")
SONIC_VOICE = _env("WPUM_SONIC_VOICE", "tiffany")  # American English voice

# Resource names
TABLES = {
    "students": f"{PREFIX}-students",
    "requests": f"{PREFIX}-requests",
    "outbox": f"{PREFIX}-outbox",        # SIMULATED SMS to registered guardians
    "audit": f"{PREFIX}-audit",
    "absences": f"{PREFIX}-absences",
    "counters": f"{PREFIX}-counters",    # per-call limits used by the hook
}
TOOLS_LAMBDA = f"{PREFIX}-front-office-tools"
HOOK_LAMBDA = f"{PREFIX}-hook-guard"
GUARDIAN_LAMBDA = f"{PREFIX}-guardian-phone"
GATEWAY_NAME = f"{PREFIX}-front-office-gw"
GATEWAY_TARGET = "frontdesk"          # tool names become frontdesk___<tool>
HARNESS_TOOL_NAME = "office"          # allowedTools selectors: @office/frontdesk___<tool>
HARNESS_NAME = f"{PREFIX}_front_office"
POLICY_ENGINE_NAME = f"{PREFIX}_front_office_policies"
GUARDRAIL_NAME = f"{PREFIX}-front-office-output"
GUARDRAIL_BLOCKED_OUTPUT = ("For a child's safety I can't share that on a call. "
                            "I can send it to the guardian's registered phone instead.")

ROLE_NAMES = {
    "tools": f"{PREFIX}-tools-lambda-role",
    "hook": f"{PREFIX}-hook-lambda-role",
    "guardian": f"{PREFIX}-guardian-lambda-role",
    "gateway": f"{PREFIX}-gateway-role",
    "harness": f"{PREFIX}-harness-role",
}

# Per-call limits enforced by the before_tool_call hook (not by the prompt)
MAX_PICKUP_REQUESTS_PER_CALL = 1
MAX_PRIVATE_ANSWERS_PER_CALL = 2
MAX_ABSENCE_REPORTS_PER_CALL = 2

OUTPUTS_FILE = os.path.join(os.path.dirname(__file__), "infra", "outputs.json")

TOOL_NAMES = [
    "report_absence",
    "bus_timetable",
    "school_events",
    "request_pickup_change",
    "send_private_answer_to_guardian",
    "transfer_to_human",
]
