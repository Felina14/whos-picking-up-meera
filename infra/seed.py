"""Load the fictional school into DynamoDB and clear old demo messages.

    python infra/seed.py          # reset students, keep history
    python infra/seed.py --wipe   # also clear requests, outbox, audit, counters, absences
"""
import argparse
import os
import sys

import boto3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config as C  # noqa: E402
from common.seed_data import STUDENTS  # noqa: E402

ddb = boto3.resource("dynamodb", region_name=C.REGION)

KEYS = {"requests": ["request_id"], "outbox": ["message_id"], "audit": ["call_id", "ts"],
        "counters": ["call_id", "tool"], "absences": ["absence_id"]}


def wipe(k):
    t = ddb.Table(C.TABLES[k])
    items = t.scan(ProjectionExpression=", ".join(f"#{i}" for i in range(len(KEYS[k]))),
                   ExpressionAttributeNames={f"#{i}": n for i, n in enumerate(KEYS[k])}).get("Items", [])
    with t.batch_writer() as b:
        for it in items:
            b.delete_item(Key=it)
    print(f"cleared {len(items)} from {t.name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wipe", action="store_true")
    a = ap.parse_args()
    t = ddb.Table(C.TABLES["students"])
    for s in STUDENTS:
        t.put_item(Item=s)
    print(f"loaded {len(STUDENTS)} students")
    if a.wipe:
        for k in KEYS:
            wipe(k)


if __name__ == "__main__":
    main()
