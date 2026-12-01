"""The phone line: Nova Sonic is the ears and the mouth, the harness is the brain.

    python voice/phone_line.py          # needs Python 3.12+, a mic and speakers

Nova Sonic gets exactly one tool, ask_front_office. It knows nothing about any
student, so it has nothing to leak; every decision comes back from the harness
through Gateway, Cedar, hooks and the Guardrail.
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config as C  # noqa: E402
from common.brain import FrontOfficeBrain  # noqa: E402
from common.voice_prompt import VOICE_PROMPT, GreetOnce  # noqa: E402

from strands import tool  # noqa: E402
from strands.bidi import BidiAgent  # noqa: E402
from strands.bidi.io import AudioIO  # noqa: E402
from strands.bidi.models.bedrock import BedrockNovaSonicModel  # noqa: E402


brain = FrontOfficeBrain()


@tool
def ask_front_office(caller_said: str) -> str:
    """Pass the caller's words to the front office and get the reply to say.

    Args:
        caller_said: What the caller said, as close to verbatim as possible.
    """
    t = brain.ask(caller_said)
    print(f"\n  caller  : {caller_said}\n  office  : {t.reply}\n"
          f"  [tools: {', '.join(t.tools_used) or '-'} | guardrail: {t.guardrail_action} | {t.seconds}s"
          f"{' | FALLBACK TRANSFER' if t.fallback_transfer else ''}]", flush=True)
    return t.reply


async def transcript(event):
    if event.get("type") == "bidi_transcript_delta":
        who = "CALLER" if event.get("role") == "user" else "LINE"
        print(f"[{who}] {event.get('delta', '')}", end="", flush=True)
    elif event.get("type") == "bidi_transcript_stop":
        print(flush=True)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aec", action="store_true", help="echo cancellation for laptop speakers (headphones need none)")
    a = ap.parse_args()
    model = BedrockNovaSonicModel(model_id=C.SONIC_MODEL_ID, voice=C.SONIC_VOICE, region=C.REGION)
    agent = BidiAgent(model=model, tools=[ask_front_office], system_prompt=VOICE_PROMPT)
    audio = AudioIO(audio_processor=True) if a.aec else AudioIO()
    print("Connecting (warming up the front office session)...", flush=True)
    w = await asyncio.to_thread(brain.warm_up)  # silent: the caller never hears this turn
    print(f"Warm-up {w.seconds}s{' | error: ' + w.error if w.error else ''}")
    print(f"Call {brain.call_id} open. Speak now. Ctrl-C to hang up.")
    await agent.run(inputs=[GreetOnce(), audio.input()], outputs=[audio.output(), transcript])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nCall ended.")
