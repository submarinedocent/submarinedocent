#!/usr/bin/env python3
"""Every era in the Eternal Patrol records is reachable from the era menu.

The menu values (pre-ww2, ww2, post-ww2) differ from the record values
(pre-wwii, wwii, post-wwii), and ERA_RECORD_VALUE in web/eternal-patrol.html
translates them.  Until 2 December 2026 only pre-ww2 was translated, so the
WW2 and Post WW2 filters showed no boats.

    python3 _test/test_eternal_patrol_era_filter.py
"""
import collections
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    with open(os.path.join(REPO, "web", "eternal-patrol.html"), encoding="utf-8") as f:
        page = f.read()
    select = re.search(r'<select id="era">(.*?)</select>', page, re.S)
    check("era menu found", select)
    options = re.findall(r'<option value="([^"]+)"', select.group(1)) if select else []
    m = re.search(r"const ERA_RECORD_VALUE = \{(.*?)\};", page, re.S)
    check("ERA_RECORD_VALUE found", m)
    mapping = dict(re.findall(r"'([^']+)':\s*'([^']+)'", m.group(1))) if m else {}

    counts = collections.Counter()
    with open(os.path.join(REPO, "corpora", "eternal_patrol.jsonl"), encoding="utf-8") as f:
        for line in f:
            if line.strip():
                counts[json.loads(line).get("era")] += 1
    print(f"  records by era: {dict(counts)}")

    for opt in options:
        if opt == "all":
            continue
        n = counts.get(opt, 0) + counts.get(mapping.get(opt), 0)
        check(f"menu option {opt!r} matches some records", n > 0, f"0 records (mapping {mapping.get(opt)!r})")
    reachable = set(options) | {mapping[o] for o in options if o in mapping}
    for era in counts:
        check(f"record era {era!r} is reachable from the menu", era in reachable)

    print(f"{len(failures)} failures")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
