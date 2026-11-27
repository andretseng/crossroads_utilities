#!/usr/bin/env python3
"""facts_overlap.py LEDGER_A LEDGER_B : how much two runs' facts agree (user 2026-11-24: with good tools "the model only affects the
answer": the facts should be almost the same whatever the model). Facts are compared by (tool, kind, subject, file name, first line,
value) - never by id or order. Prints the sizes, the overlap by tool, and the facts only one side has. Exit 0. Standard library only."""
import json, os, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger  # noqa: E402


def keys(d):
    out = Counter()
    for f in ledger._read(Path(d), ledger.FACTS):
        c = f["cite"]
        out[(f["tool"], f["kind"], f["subject"], os.path.basename(c["file"]), c["first"], json.dumps(f["value"], sort_keys=True))] += 0 or 1
    return out


def main(argv=None):
    a, b = (argv or sys.argv[1:3])
    ka, kb = keys(a), keys(b)
    sa, sb = set(ka), set(kb)
    both = sa & sb
    print(f"A {len(sa)} distinct facts, B {len(sb)}, both {len(both)}, Jaccard {len(both) / max(1, len(sa | sb)):.2f}")
    for tool in sorted({k[0] for k in sa | sb}):
        ta, tb = {k for k in sa if k[0] == tool}, {k for k in sb if k[0] == tool}
        print(f"  {tool:15} A {len(ta):4}  B {len(tb):4}  both {len(ta & tb):4}")
    # what matters for the answer: facts that a claim of either run rests on
    def used(d):
        facts = {f["id"]: f for f in ledger._read(Path(d), ledger.FACTS)}
        ids = {b for c in ledger.live_claims(Path(d)) for b in c["basis"]}
        return {(f["tool"], f["kind"], f["subject"], os.path.basename(f["cite"]["file"]), f["cite"]["first"], json.dumps(f["value"], sort_keys=True))
                for i, f in facts.items() if i in ids}
    ua, ub = used(a), used(b)
    print(f"cited by claims: A {len(ua)}, B {len(ub)}, both {len(ua & ub)}, Jaccard {len(ua & ub) / max(1, len(ua | ub)):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
