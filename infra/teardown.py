"""Delete everything deploy.py created (fictional data only)."""
import json
import os
import sys
import time

import boto3
from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config as C  # noqa: E402

S = boto3.Session(region_name=C.REGION)
ctl, lam, iam, ddb, bedrock = (S.client(x) for x in
                                ("bedrock-agentcore-control", "lambda", "iam", "dynamodb", "bedrock"))
OUT = json.load(open(C.OUTPUTS_FILE)) if os.path.exists(C.OUTPUTS_FILE) else {}


def quiet(fn, *a, **k):
    try:
        fn(*a, **k)
    except ClientError as e:
        print("  skip:", e.response["Error"]["Code"])


if OUT.get("harness_id"):
    print("harness"); quiet(ctl.delete_harness, harnessId=OUT["harness_id"])
if OUT.get("gateway_id"):
    gid = OUT["gateway_id"]
    for t in ctl.list_gateway_targets(gatewayIdentifier=gid).get("items", []):
        print("target", t["name"]); quiet(ctl.delete_gateway_target, gatewayIdentifier=gid, targetId=t["targetId"])
    time.sleep(10)
    print("gateway"); quiet(ctl.delete_gateway, gatewayIdentifier=gid)
if OUT.get("policy_engine_id"):
    pe = OUT["policy_engine_id"]
    for p in ctl.list_policies(policyEngineId=pe).get("policies", []):
        quiet(ctl.delete_policy, policyEngineId=pe, policyId=p["policyId"])
    time.sleep(10)
    print("policy engine"); quiet(ctl.delete_policy_engine, policyEngineId=pe)
if OUT.get("guardrail_id"):
    print("guardrail"); quiet(bedrock.delete_guardrail, guardrailIdentifier=OUT["guardrail_id"])
for fn in (C.TOOLS_LAMBDA, C.HOOK_LAMBDA, C.GUARDIAN_LAMBDA):
    print("lambda", fn); quiet(lam.delete_function, FunctionName=fn)
for name in C.ROLE_NAMES.values():
    print("role", name)
    quiet(iam.delete_role_policy, RoleName=name, PolicyName="inline")
    quiet(iam.delete_role, RoleName=name)
for t in C.TABLES.values():
    print("table", t); quiet(ddb.delete_table, TableName=t)
if os.path.exists(C.OUTPUTS_FILE):
    os.remove(C.OUTPUTS_FILE)
print("done")
