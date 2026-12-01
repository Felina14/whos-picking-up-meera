"""Small helpers for what the guardian reads: school-local time and a fixed relationship list.

Used by the tools Lambda and the guardian page Lambda (both packages include common/).
"""
import re
import time
from datetime import datetime, timedelta, timezone

# Chennai. India has no daylight saving, so a fixed offset is exact and needs no tz database.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def ist_now():
    return datetime.now(IST)


def ist_hhmm(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else int(epoch), IST).strftime("%H:%M")


def ist_date(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else int(epoch), IST).strftime("%Y-%m-%d")


# The parent never sees the model's free text, only one of these.
RELATIONSHIPS = ("parent", "grandparent", "relative", "driver", "family friend", "other")
_WORDS = {
    "parent": {"parent", "mother", "father", "mom", "mum", "mummy", "mommy", "dad", "daddy", "papa", "amma",
               "appa", "mata", "pita", "maa"},
    "grandparent": {"grandparent", "grandmother", "grandfather", "grandma", "grandpa", "granny", "paati",
                    "thatha", "patti", "nani", "nana", "dadi", "ajji", "ajja"},
    "relative": {"relative", "uncle", "aunt", "aunty", "auntie", "brother", "sister", "cousin", "anna", "akka",
                 "thambi", "thangai", "bhaiya", "bhai", "didi", "chacha", "chachi", "mama", "maama", "mami",
                 "chithi", "chithappa", "periyappa", "periyamma", "mausi", "bua"},
    "driver": {"driver", "chauffeur"},
    "family friend": {"friend", "neighbour", "neighbor"},
}
_FILLER = {"my", "her", "his", "their", "the", "a", "an", "of", "child", "childs", "kid", "kids", "family",
           "s", "is", "our", "own", "elder", "younger", "older", "big", "little", "maternal", "paternal"}


def relationship_category(said):
    """Map the caller's words to RELATIONSHIPS. Exactly one category and no unknown words, or 'other'.
    'my driver' -> driver; 'parent offspring' -> other (unknown word); 'Karthik's friend' -> other."""
    words = re.findall(r"[a-z]+", (said or "").lower())
    words = [w for w in words if w not in _FILLER]
    if not words:
        return "other"
    hits = set()
    for w in words:
        cats = [c for c, ws in _WORDS.items() if w in ws]
        if not cats:
            return "other"
        hits.update(cats)
    if "family friend" in hits and words == ["family", "friend"]:
        return "family friend"
    return hits.pop() if len(hits) == 1 else "other"
