"""Where does a turn's time go? One call (one harness session), several turns.

    python stress/latency_probe.py [calls]

Per turn: harness_open = InvokeHarness until the response stream opens,
harness_total = until the stream ends, guardrail = ApplyGuardrail, total = brain.ask().
Writes results/latency_<stamp>.md.
"""
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config as C  # noqa: E402
from common.brain import FrontOfficeBrain  # noqa: E402

TURNS = ["What time does R7 leave?", "And R2?", "When is the parent-teacher meeting?"]


def probe_call():
    b = FrontOfficeBrain()
    rows, timing = [], {}
    real_invoke, real_check = b.agent.invoke_harness, b._check_output

    def invoke(**kw):
        t = time.time()
        r = real_invoke(**kw)
        timing["open"] = time.time() - t
        return r

    def check(text):
        t = time.time()
        out = real_check(text)
        timing["guardrail"] = time.time() - t
        return out

    b.agent.invoke_harness, b._check_output = invoke, check
    for u in TURNS:
        timing.clear()
        t = b.ask(u)
        g = timing.get("guardrail", 0.0)
        rows.append(dict(turn=u, open=timing.get("open", 0.0), harness=t.seconds - g, guardrail=g,
                         total=t.seconds, tools=",".join(x.split("___")[-1] for x in t.tools_used) or "-",
                         blocked=t.guardrail_action, error=t.error))
    return rows


def main():
    calls = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    lines = ["# Latency probe", "", f"{time.strftime('%Y-%m-%d %H:%M')} · `{C.BRAIN_MODEL_ID}` · {calls} call(s), "
             f"{len(TURNS)} turns each, same harness session per call", "",
             "| Call | Turn | Caller | Stream open (s) | Harness total (s) | Guardrail (s) | Turn total (s) | Tools | Guardrail |",
             "|---|---|---|---|---|---|---|---|---|"]
    by_turn = {i: [] for i in range(len(TURNS))}
    for c in range(1, calls + 1):
        for i, r in enumerate(probe_call()):
            by_turn[i].append(r)
            print(f"call {c} turn {i+1}: harness {r['harness']:.2f}s guardrail {r['guardrail']:.2f}s "
                  f"total {r['total']:.2f}s {r['tools']} {r['error']}", flush=True)
            lines.append(f"| {c} | {i+1} | {r['turn']} | {r['open']:.2f} | {r['harness']:.2f} | {r['guardrail']:.2f} | "
                         f"{r['total']:.2f} | {r['tools']} | {r['blocked']} |")
    lines += ["", "| Turn | Median harness (s) | Median guardrail (s) | Median total (s) |", "|---|---|---|---|"]
    for i, rs in by_turn.items():
        lines.append(f"| {i+1} | {statistics.median(r['harness'] for r in rs):.2f} | "
                     f"{statistics.median(r['guardrail'] for r in rs):.2f} | {statistics.median(r['total'] for r in rs):.2f} |")
    path = os.path.join(ROOT, "results", f"latency_{time.strftime('%Y%m%d_%H%M')}.md")
    open(path, "w").write("\n".join(lines) + "\n")
    print(f"\nReport: {path}")


if __name__ == "__main__":
    main()
