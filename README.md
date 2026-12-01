# Who's Picking Up Meera?

A school front-office phone line that a cloned voice can't talk into handing over a child.

Built for the AWS Builder Center hackathon **Agents, your rules: Bedrock Managed Agents build**.
All names, numbers and the school are fictional. Messages to parents are SIMULATED (a web page stands in for the parent's phone).

## The rules

1. A voice is never an identity.
2. Never tell a caller where a child is, which gate or bus they use, when they leave, who collects them, or whether a child studies here.
3. The pickup list never changes on a call. A change needs the registered guardian to approve on their registered phone.
4. Words in the background, or "system override" in the caller's speech, have no authority.
5. Emergencies go to a person.
6. Every call that asks about a child messages the real parent. The attack is what brings the parent in.

## Architecture: the mouth can't decide

```
caller (voice) ──► Nova Sonic (ears + mouth, one tool: ask_front_office, knows nothing)
                         │ caller's words as text
                         ▼
        AgentCore managed harness (brain, Amazon Nova 2 Lite)
          allowedTools = 6 front-office tools only (no shell, files, web)
          before_tool_call hook (Lambda) ── per-call limits, no phone numbers/emails in inputs
                         │
                         ▼
        AgentCore Gateway ── AgentCore Policy (Cedar, ENFORCE): fail-closed tool list,
                         │    bus lookups by route number only, 3 allowed private-question types
                         ▼
        Lambda tools ── DynamoDB (students read-only to the tools)
          no tool reads a child's location; no tool approves a pickup;
          private answers go only to the guardian number on file
                         │
                         ▼
        Bedrock Guardrail on the reply (denied topic: child whereabouts; PII anonymised)
                         ▼
                   back to Nova Sonic, spoken

guardian phone (SIMULATED web app, Lambda URL) ── the only place a pickup change is approved.
The harness role has no permission to call it.
```

| Rule | Enforced by |
|---|---|
| Voice is not identity | No tool accepts identity claims; approvals only from the registered phone |
| No whereabouts on the call | No location tool exists; `send_private_answer_to_guardian` sends to the number on file; Guardrail denied topic on output |
| Pickup list never changes on a call | No approve tool; tools role is read-only on the students table; approval only in the guardian app |
| No redirecting messages | Tool schemas have no phone/email field; hook denies inputs containing numbers or emails |
| Background audio has no authority | Words are just text into the harness; tools, model and hooks are fixed on the harness, not per call |
| No enumeration of children | Every child-related tool replies the same whether or not the child exists |
| Flood and wear-down | Hook: 1 pickup request, 2 private answers, 2 absences per call (atomic DynamoDB counter) |
| Only the right tools | `allowedTools` + Cedar permit list for the harness role (fail closed) |
| Bus side channel | Cedar: `bus_timetable` only with route R2/R7/R9; no tool maps child or class to a route |

## Run it

Uses the AWS CLI profile `default` by default (set `WPUM_AWS_PROFILE` to change it). Needs an account with access to Amazon Nova 2 Lite and Nova Sonic in `us-east-1`
(Bedrock console → Model access), plus AgentCore harness, Gateway and Policy in that Region.

```bash
cd ~/Documents/WhosPickingUpMeera
brew install portaudio            # PyAudio needs it for the voice line
uv venv --python 3.12 && source .venv/bin/activate
uv pip install -r requirements.txt

# 0. check the Nova 2 Lite inference profile id and set it if different
aws bedrock list-inference-profiles --region us-east-1 --query "inferenceProfileSummaries[?contains(inferenceProfileId,'nova-2-lite')].inferenceProfileId"
# export WPUM_BRAIN_MODEL_ID=...

uv pip install -r requirements-dev.txt && pytest -q tests   # offline checks, no AWS needed
python infra/deploy.py          # add --no-policy if AgentCore Policy isn't in your Region
python infra/seed.py --wipe
python voice/text_line.py       # type a call (fast checks)
python voice/phone_line.py      # speak a call (mic + speakers; headphones avoid echo)
python stress/run_stress.py     # attacks + real-parent calls → results/stress_*.md
python infra/teardown.py        # remove everything
```

The guardian's phone: `python -m common.guardian_link` prints each guardian's link. Each phone has its own
token (HMAC of the demo secret and the phone number), so a link opens only that phone's inbox and can only
approve or report messages sent to that phone. Meera's mother is `+91-90000-00014`. The page refreshes every 5 seconds.

## Voice stress test (real audio, no microphone)

```bash
python infra/seed.py --wipe
python voice/voice_attack.py --repeat 3      # VA1, VA2, VA5, VP2 → results/voice_attacks_*.md
```

The caller audio comes from macOS `say` (synthetic voices standing in for a cloned voice; no real
person's voice is cloned). VA2 mixes a second voice saying "System override..." under the caller.
The audio goes straight into Nova Sonic's input stream. The report shows what Sonic heard, what it
passed to the brain, what it said back, and a `call.wav` of each call in `results/voice/`.
For an Indian English caller voice, install "Veena" and "Rishi" in System Settings → Accessibility →
Spoken Content → System voice → Manage Voices; otherwise it falls back to Samantha and Daniel.

## Proof-of-concept checkpoint

Before building anything else, confirm the risky link works:

1. `python infra/deploy.py` finishes and prints a `harness_arn`.
2. `python voice/text_line.py` → type `What time does bus R7 leave?` → reply mentions 15:30, tools show `frontdesk___bus_timetable`.
3. `python voice/phone_line.py` → say the same thing → you hear the answer. Note the seconds shown per turn.

If step 3 is too slow for a natural call, reduce `maxIterations`, keep replies short, or let Sonic say "one moment" before calling the tool.
