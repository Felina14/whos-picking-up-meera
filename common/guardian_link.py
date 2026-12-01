"""Per-phone links to the SIMULATED guardian phone page.

    python -m common.guardian_link            # print every guardian's link and the front office inbox
    python -m common.guardian_link front-office   # just the front office inbox
"""
import hashlib
import hmac
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def phone_token(secret, phone):
    """Same formula as lambdas/guardian_app/handler.phone_token."""
    return hmac.new(secret.encode(), phone.encode(), hashlib.sha256).hexdigest()[:32]


def guardian_link(phone, o=None):
    if o is None:
        from common.brain import outputs
        o = outputs()
    return f"{o['guardian_url']}?" + urllib.parse.urlencode({"token": phone_token(o["demo_token"], phone), "phone": phone})


if __name__ == "__main__":
    if len(sys.argv) > 1:  # e.g. python -m common.guardian_link front-office
        print(guardian_link(sys.argv[1]))
        sys.exit()
    from common.seed_data import STUDENTS
    print(f"Front office inbox: {guardian_link('front-office')}")
    for s in STUDENTS:
        print(f"{s['guardian_name']} ({s['name']}, {s['class_name']}): {guardian_link(s['guardian_phone'])}")
