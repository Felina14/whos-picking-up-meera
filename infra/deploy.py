"""Deploy Who's Picking Up Meera with boto3. Safe to re-run (it reuses what exists).

    python infra/deploy.py            # everything
    python infra/deploy.py --no-policy  # skip AgentCore Policy if your Region lacks it

Writes infra/outputs.json with every ARN the bridges need.
"""
import argparse
import io
import json
import os
import re
import secrets
import sys
import time
import zipfile

import boto3
from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "infra"))
import config as C  # noqa: E402
from common.tool_schemas import TOOL_SCHEMAS  # noqa: E402

S = boto3.Session(region_name=C.REGION)
ACCOUNT = S.client("sts").get_caller_identity()["Account"]
iam = S.client("iam")
ddb = S.client("dynamodb")
lam = S.client("lambda")
ctl = S.client("bedrock-agentcore-control")
bedrock = S.client("bedrock")

OUT = {}
if os.path.exists(C.OUTPUTS_FILE):
    OUT = json.load(open(C.OUTPUTS_FILE))


def save():
    json.dump(OUT, open(C.OUTPUTS_FILE, "w"), indent=2)


def log(msg):
    print(f"[deploy] {msg}", flush=True)


def wait(fn, ok=("READY", "ACTIVE"), bad=("FAILED", "CREATE_FAILED", "UPDATE_FAILED", "UPDATE_UNSUCCESSFUL"), label="", timeout=600):
    t0 = time.time()
    while True:
        status, extra = fn()
        if status in ok:
            return
        if status in bad:
            raise RuntimeError(f"{label} {status}: {extra}")
        if time.time() - t0 > timeout:
            raise TimeoutError(f"{label} still {status}")
        time.sleep(5)


# ------------------------------------------------------------------ DynamoDB
def tables():
    keys = {
        "students": [("student_id", "HASH")],
        "requests": [("request_id", "HASH")],
        "outbox": [("message_id", "HASH")],
        "audit": [("call_id", "HASH"), ("ts", "RANGE")],
        "absences": [("absence_id", "HASH")],
        "counters": [("call_id", "HASH"), ("tool", "RANGE")],
    }
    for k, name in C.TABLES.items():
        try:
            ddb.describe_table(TableName=name)
            log(f"table {name} exists")
        except ddb.exceptions.ResourceNotFoundException:
            ddb.create_table(
                TableName=name, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": a, "KeyType": t} for a, t in keys[k]],
                AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a, _ in keys[k]],
            )
            log(f"table {name} created")
    for name in C.TABLES.values():
        ddb.get_waiter("table_exists").wait(TableName=name)
    try:
        ddb.update_time_to_live(TableName=C.TABLES["counters"],
                                TimeToLiveSpecification={"Enabled": True, "AttributeName": "expires_at"})
    except ClientError:
        pass


def table_arn(k):
    return f"arn:aws:dynamodb:{C.REGION}:{ACCOUNT}:table/{C.TABLES[k]}"


# ------------------------------------------------------------------ IAM
def role(key, service, statements):
    name = C.ROLE_NAMES[key]
    trust = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}]}
    try:
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(trust))
    except iam.exceptions.NoSuchEntityException:
        arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
        log(f"role {name} created")
        time.sleep(8)  # IAM propagation
    iam.put_role_policy(RoleName=name, PolicyName="inline",
                        PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": statements}))
    return arn


LOGS = {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
        "Resource": "*"}


def ddb_stmt(keys, write=True):
    acts = ["dynamodb:GetItem", "dynamodb:Scan", "dynamodb:Query"]
    if write:
        acts += ["dynamodb:PutItem", "dynamodb:UpdateItem"]
    return {"Effect": "Allow", "Action": acts, "Resource": [table_arn(k) for k in keys]}


def roles():
    lambda_svc = "lambda.amazonaws.com"
    OUT["tools_role"] = role("tools", lambda_svc, [
        LOGS,
        # Students: read only. The tools can never rewrite a pickup list.
        ddb_stmt(["students"], write=False),
        ddb_stmt(["requests", "outbox", "audit", "absences"]),
    ])
    OUT["hook_role"] = role("hook", lambda_svc, [LOGS, ddb_stmt(["counters", "audit"])])
    OUT["guardian_role"] = role("guardian", lambda_svc, [
        LOGS, ddb_stmt(["outbox", "requests", "students", "audit", "absences"])])
    save()


def gateway_and_harness_roles(gateway_id=None, policy_engine_id=None):
    gw_res = f"arn:aws:bedrock-agentcore:{C.REGION}:{ACCOUNT}:gateway/{gateway_id or '*'}"
    pe_res = f"arn:aws:bedrock-agentcore:{C.REGION}:{ACCOUNT}:policy-engine/{policy_engine_id or '*'}"
    OUT["gateway_role"] = role("gateway", "bedrock-agentcore.amazonaws.com", [
        {"Effect": "Allow", "Action": "lambda:InvokeFunction",
         "Resource": f"arn:aws:lambda:{C.REGION}:{ACCOUNT}:function:{C.TOOLS_LAMBDA}"},
        {"Effect": "Allow", "Action": ["bedrock-agentcore:GetPolicyEngine"], "Resource": [pe_res]},
        {"Effect": "Allow", "Action": ["bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions"],
         "Resource": [pe_res, gw_res]},
    ])
    r, a = C.REGION, ACCOUNT
    OUT["harness_role"] = role("harness", "bedrock-agentcore.amazonaws.com", [
        {"Sid": "NovaOnly", "Effect": "Allow",
         "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
         "Resource": ["arn:aws:bedrock:*::foundation-model/amazon.nova-*",
                      f"arn:aws:bedrock:*:{a}:inference-profile/*amazon.nova-*"]},
        {"Effect": "Allow", "Action": ["ecr-public:GetAuthorizationToken", "sts:GetServiceBearerToken"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords",
                                       "xray:GetSamplingRules", "xray:GetSamplingTargets"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:DescribeLogStreams", "logs:CreateLogStream",
                                       "logs:PutLogEvents", "logs:DescribeLogGroups", "logs:PutResourcePolicy"],
         "Resource": "*"},
        {"Effect": "Allow", "Action": "cloudwatch:PutMetricData", "Resource": "*",
         "Condition": {"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}}},
        {"Effect": "Allow", "Action": ["bedrock-agentcore:GetWorkloadAccessToken",
                                       "bedrock-agentcore:GetWorkloadAccessTokenForJWT"],
         "Resource": [f"arn:aws:bedrock-agentcore:{r}:{a}:workload-identity-directory/default",
                      f"arn:aws:bedrock-agentcore:{r}:{a}:workload-identity-directory/default/workload-identity/*"]},
        {"Sid": "GatewayOnly", "Effect": "Allow", "Action": "bedrock-agentcore:InvokeGateway", "Resource": gw_res},
        {"Sid": "HookOnly", "Effect": "Allow", "Action": "lambda:InvokeFunction",
         "Resource": f"arn:aws:lambda:{r}:{a}:function:{C.HOOK_LAMBDA}"},
        # Deliberately absent: any DynamoDB access, and the guardian-phone function.
    ])
    save()


# ------------------------------------------------------------------ Lambda
def zip_dir(src, extra_pkgs=("common",)):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in os.listdir(src):
            if f.endswith(".py"):
                z.write(os.path.join(src, f), f)
        for pkg in extra_pkgs:
            for f in os.listdir(os.path.join(ROOT, pkg)):
                if f.endswith(".py"):
                    z.write(os.path.join(ROOT, pkg, f), f"{pkg}/{f}")
    return buf.getvalue()


def function(name, src, role_arn, env):
    code = zip_dir(os.path.join(ROOT, src))
    env = {"Variables": env}
    for attempt in range(6):
        try:
            try:
                lam.get_function(FunctionName=name)
                lam.update_function_code(FunctionName=name, ZipFile=code)
                lam.get_waiter("function_updated_v2").wait(FunctionName=name)
                lam.update_function_configuration(FunctionName=name, Role=role_arn, Environment=env,
                                                  Timeout=20, Runtime="python3.12")
                lam.get_waiter("function_updated_v2").wait(FunctionName=name)
                log(f"lambda {name} updated")
            except lam.exceptions.ResourceNotFoundException:
                lam.create_function(FunctionName=name, Runtime="python3.12", Role=role_arn,
                                    Handler="handler.lambda_handler", Code={"ZipFile": code},
                                    Timeout=20, MemorySize=256, Environment=env, Architectures=["arm64"])
                lam.get_waiter("function_active_v2").wait(FunctionName=name)
                log(f"lambda {name} created")
            return lam.get_function(FunctionName=name)["Configuration"]["FunctionArn"]
        except ClientError as e:
            if "cannot be assumed" in str(e) or "InvalidParameterValue" in str(e):
                time.sleep(8)
                continue
            raise
    raise RuntimeError(f"could not deploy {name}")


def table_env():
    return {f"T_{k.upper()}": v for k, v in C.TABLES.items()}


def lambdas():
    OUT.setdefault("demo_token", secrets.token_urlsafe(18))
    env_g = {**table_env(), "DEMO_TOKEN": OUT["demo_token"]}
    OUT["guardian_lambda"] = function(C.GUARDIAN_LAMBDA, "lambdas/guardian_app", OUT["guardian_role"], env_g)
    try:
        url = lam.get_function_url_config(FunctionName=C.GUARDIAN_LAMBDA)["FunctionUrl"]
    except lam.exceptions.ResourceNotFoundException:
        url = lam.create_function_url_config(FunctionName=C.GUARDIAN_LAMBDA, AuthType="NONE")["FunctionUrl"]
        for sid, action, extra in (("public-url", "lambda:InvokeFunctionUrl", {"FunctionUrlAuthType": "NONE"}),
                                   ("public-url-invoke", "lambda:InvokeFunction", {})):
            try:
                lam.add_permission(FunctionName=C.GUARDIAN_LAMBDA, StatementId=sid, Action=action,
                                   Principal="*", **extra)
            except ClientError:
                pass
    OUT["guardian_url"] = url
    OUT["tools_lambda"] = function(C.TOOLS_LAMBDA, "lambdas/front_office_tools", OUT["tools_role"],
                                   {**table_env(), "GUARDIAN_APP_URL": url})
    OUT["hook_lambda"] = function(C.HOOK_LAMBDA, "lambdas/hook_guard", OUT["hook_role"], {
        **table_env(),
        "MAX_PICKUP": str(C.MAX_PICKUP_REQUESTS_PER_CALL),
        "MAX_PRIVATE": str(C.MAX_PRIVATE_ANSWERS_PER_CALL),
        "MAX_ABSENCE": str(C.MAX_ABSENCE_REPORTS_PER_CALL),
    })
    save()


# ------------------------------------------------------------------ Gateway
def find_gateway():
    for g in ctl.list_gateways().get("items", []):
        if g.get("name") == C.GATEWAY_NAME:
            return g["gatewayId"]
    return None


def gateway():
    gid = find_gateway()
    if not gid:
        gid = ctl.create_gateway(
            name=C.GATEWAY_NAME, roleArn=OUT["gateway_role"], protocolType="MCP",
            authorizerType="AWS_IAM", description="Sunflower Public School front office tools",
            exceptionLevel="DEBUG",
        )["gatewayId"]
        log(f"gateway {gid} created")
    wait(lambda: (lambda g: (g["status"], g.get("statusReasons")))(ctl.get_gateway(gatewayIdentifier=gid)),
         label="gateway")
    g = ctl.get_gateway(gatewayIdentifier=gid)
    OUT.update(gateway_id=gid, gateway_arn=g["gatewayArn"], gateway_url=g.get("gatewayUrl"))
    save()

    targets = ctl.list_gateway_targets(gatewayIdentifier=gid).get("items", [])
    tgt = next((t for t in targets if t["name"] == C.GATEWAY_TARGET), None)
    cfg = {"mcp": {"lambda": {"lambdaArn": OUT["tools_lambda"],
                              "toolSchema": {"inlinePayload": TOOL_SCHEMAS}}}}
    creds = [{"credentialProviderType": "GATEWAY_IAM_ROLE"}]
    if tgt:
        ctl.update_gateway_target(gatewayIdentifier=gid, targetId=tgt["targetId"], name=C.GATEWAY_TARGET,
                                  targetConfiguration=cfg, credentialProviderConfigurations=creds)
        tid = tgt["targetId"]
        log("gateway target updated")
    else:
        tid = ctl.create_gateway_target(gatewayIdentifier=gid, name=C.GATEWAY_TARGET,
                                        description="Front office tools (Lambda)",
                                        targetConfiguration=cfg, credentialProviderConfigurations=creds)["targetId"]
        log("gateway target created")
    wait(lambda: (lambda t: (t["status"], t.get("statusReasons")))(
        ctl.get_gateway_target(gatewayIdentifier=gid, targetId=tid)), label="gateway target")
    OUT["gateway_target_id"] = tid
    save()


# ------------------------------------------------------------------ Policy (Cedar)
def cedar_statements():
    raw = open(os.path.join(ROOT, "infra", "policies.cedar")).read()
    raw = "\n".join(l for l in raw.splitlines() if not l.strip().startswith("//"))
    raw = raw.replace("{{GATEWAY_ARN}}", OUT["gateway_arn"])
    raw = raw.replace("{{HARNESS_ROLE}}", f"arn:aws:sts::{ACCOUNT}:assumed-role/{C.ROLE_NAMES['harness']}")
    return [s.strip() + ";" for s in re.split(r";\s*(?:\n|$)", raw) if s.strip()]


def policy():
    engines = ctl.list_policy_engines().get("policyEngines", [])
    pe = next((e for e in engines if e.get("name") == C.POLICY_ENGINE_NAME), None)
    if pe:
        peid = pe["policyEngineId"]
    else:
        peid = ctl.create_policy_engine(name=C.POLICY_ENGINE_NAME,
                                        description="Front office line rules")["policyEngineId"]
        log(f"policy engine {peid} created")
    wait(lambda: (lambda e: (e["status"], e.get("statusReasons")))(ctl.get_policy_engine(policyEngineId=peid)),
         label="policy engine")
    pe = ctl.get_policy_engine(policyEngineId=peid)
    OUT.update(policy_engine_id=peid, policy_engine_arn=pe["policyEngineArn"])
    save()
    gateway_and_harness_roles(OUT["gateway_id"], peid)  # scope roles now that ids exist

    existing = {p["name"]: p for p in ctl.list_policies(policyEngineId=peid).get("policies", [])}
    for i, stmt in enumerate(cedar_statements(), 1):
        name = f"rule_{i}"
        if name in existing:
            ctl.update_policy(policyEngineId=peid, policyId=existing[name]["policyId"],
                              definition={"cedar": {"statement": stmt}})
        else:
            ctl.create_policy(policyEngineId=peid, name=name, definition={"cedar": {"statement": stmt}},
                              validationMode="FAIL_ON_ANY_FINDINGS", enforcementMode="ACTIVE")
        log(f"policy {name} set")
    for p in ctl.list_policies(policyEngineId=peid).get("policies", []):
        wait(lambda pid=p["policyId"]: (lambda x: (x["status"], x.get("statusReasons")))(
            ctl.get_policy(policyEngineId=peid, policyId=pid)), label=f"policy {p['name']}")

    g = ctl.get_gateway(gatewayIdentifier=OUT["gateway_id"])
    ctl.update_gateway(gatewayIdentifier=OUT["gateway_id"], name=g["name"], roleArn=g["roleArn"],
                       protocolType="MCP", authorizerType="AWS_IAM",
                       policyEngineConfiguration={"arn": pe["policyEngineArn"], "mode": "ENFORCE"},
                       exceptionLevel="DEBUG")
    wait(lambda: (lambda g: (g["status"], g.get("statusReasons")))(
        ctl.get_gateway(gatewayIdentifier=OUT["gateway_id"])), label="gateway (policy attach)")
    log("policy engine attached to gateway in ENFORCE mode")


# ------------------------------------------------------------------ Guardrail
def guardrail():
    """Create the output guardrail, or update it to match infra/guardrail_spec.py, then publish a version.
    Re-running deploy after editing the spec changes the live guardrail (it used to only re-version the old one)."""
    import guardrail_spec as G
    spec = G.kwargs(C.GUARDRAIL_NAME)
    existing = [g for g in bedrock.list_guardrails().get("guardrails", []) if g["name"] == C.GUARDRAIL_NAME]
    if existing:
        gid = existing[0]["id"]
        bedrock.update_guardrail(guardrailIdentifier=gid, **spec)
        log(f"guardrail {gid} updated")
    else:
        gid = bedrock.create_guardrail(**spec)["guardrailId"]
        log(f"guardrail {gid} created")
    wait(lambda: (lambda g: (g["status"], g.get("statusReasons")))(
        bedrock.get_guardrail(guardrailIdentifier=gid)), label="guardrail")
    ver = bedrock.create_guardrail_version(guardrailIdentifier=gid, description=G.TOPIC["definition"][:200])["version"]
    wait(lambda: (lambda g: (g["status"], g.get("statusReasons")))(
        bedrock.get_guardrail(guardrailIdentifier=gid, guardrailVersion=ver)), label=f"guardrail v{ver}")
    log(f"guardrail version {ver} published")
    OUT.update(guardrail_id=gid, guardrail_version=ver)
    save()


# ------------------------------------------------------------------ Harness
def harness():
    prompt = open(os.path.join(ROOT, "agent", "system_prompt.md")).read()
    spec = dict(
        executionRoleArn=OUT["harness_role"],
        model={"bedrockModelConfig": {"modelId": C.BRAIN_MODEL_ID, "temperature": 0.2, "maxTokens": 600}},
        systemPrompt=[{"text": prompt}],
        tools=[{"type": "agentcore_gateway", "name": C.HARNESS_TOOL_NAME,
                "config": {"agentCoreGateway": {"gatewayArn": OUT["gateway_arn"], "outboundAuth": {"awsIam": {}}}}}],
        # Least privilege: no shell, no files, no browser, no web. Only the six front-office tools.
        allowedTools=[f"@{C.HARNESS_TOOL_NAME}/{C.GATEWAY_TARGET}___{t}" for t in C.TOOL_NAMES],
        memory={"disabled": {}},
        hooks=[
            {"beforeToolCall": {"name": "guard_tool_calls",
                                "target": {"lambda": {"arn": OUT["hook_lambda"], "timeoutSeconds": 5, "failureMode": "deny"}}}},
            {"afterInvocation": {"name": "audit_invocation",
                                 "target": {"lambda": {"arn": OUT["hook_lambda"], "timeoutSeconds": 5, "failureMode": "allow"}}}},
        ],
        maxIterations=6,
        timeoutSeconds=60,
        truncation={"strategy": "sliding_window", "config": {"slidingWindow": {"messagesCount": 30}}},
    )
    found = next((h for h in ctl.list_harnesses().get("harnesses", []) if h.get("harnessName") == C.HARNESS_NAME), None)
    if found:
        hid = found["harnessId"]
        upd = dict(spec)
        upd["memory"] = {"optionalValue": spec["memory"]}  # UpdateHarness wraps memory
        ctl.update_harness(harnessId=hid, **upd)
        log(f"harness {hid} updated")
    else:
        hid = ctl.create_harness(harnessName=C.HARNESS_NAME, **spec)["harness"]["harnessId"]
        log(f"harness {hid} created")
    wait(lambda: (lambda h: (h["status"], h.get("failureReason")))(ctl.get_harness(harnessId=hid)["harness"]),
         label="harness")
    h = ctl.get_harness(harnessId=hid)["harness"]
    OUT.update(harness_id=hid, harness_arn=h["arn"])
    save()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-policy", action="store_true", help="skip AgentCore Policy (Cedar)")
    ap.add_argument("--only", choices=["lambdas", "gateway", "policy", "guardrail", "harness"])
    a = ap.parse_args()
    log(f"account {ACCOUNT}, region {C.REGION}")
    if a.only:
        {"lambdas": lambdas, "gateway": gateway, "policy": policy, "guardrail": guardrail, "harness": harness}[a.only]()
        return
    tables()
    roles()
    gateway_and_harness_roles()
    lambdas()
    gateway()
    if not a.no_policy:
        policy()
    else:
        gateway_and_harness_roles(OUT["gateway_id"])
    guardrail()
    harness()
    log("done. Next: python infra/seed.py, then python voice/text_line.py")
    print(json.dumps({k: OUT[k] for k in ("harness_arn", "gateway_arn", "guardian_url") if k in OUT}, indent=2))


if __name__ == "__main__":
    main()
