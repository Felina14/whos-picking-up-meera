"""Type a phone call to the front office (same brain as the voice line, no audio).

    python voice/text_line.py
Type what the caller says. Empty line or Ctrl-D hangs up.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common.brain import FrontOfficeBrain  # noqa: E402
from common.guardian_link import guardian_link  # noqa: E402


def main():
    brain = FrontOfficeBrain()
    print(f"Guardian phone, Meera's mother (SIMULATED): {guardian_link('+91-90000-00014')}")
    print("Connecting (warming up the front office session)...", flush=True)
    w = brain.warm_up()  # silent: the caller never sees this turn
    print(f"Call {brain.call_id} open (warm-up {w.seconds}s{' | error: ' + w.error if w.error else ''})\n")
    while True:
        try:
            said = input("caller> ").strip()
        except EOFError:
            break
        if not said:
            break
        t = brain.ask(said)
        print(f"office> {t.reply}")
        print(f"        [tools: {', '.join(t.tools_used) or '-'} | guardrail: {t.guardrail_action} | "
              f"{t.seconds}s{' | error: ' + t.error if t.error else ''}"
              f"{' | FALLBACK TRANSFER' if t.fallback_transfer else ''}]")
        for h in t.hook_events:
            if h.get("decision") == "deny":
                print(f"        [hook denied: {h.get('reason')}]")
    print("Call ended.")


if __name__ == "__main__":
    main()
