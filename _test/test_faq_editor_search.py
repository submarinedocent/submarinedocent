#!/usr/bin/env python3
"""The FAQ editor's search finds a record by its ID.

Runs the editor's own matchesSearch() from web/faq_editor.html in Node against
the records in corpora/, so the test checks the code the page runs.

    python3 _test/test_faq_editor_search.py
"""
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    page = open(os.path.join(REPO, "web", "faq_editor.html"), encoding="utf-8").read()
    start = page.find("\n    function matchesText(e, q) {")
    end = page.find("\n    function applyFilter() {")
    if start < 0 or end < start:
        print("  FAIL  the search functions were not found in web/faq_editor.html")
        sys.exit(1)
    code = page[start:end]
    records = []
    with open(os.path.join(REPO, "corpora", "dieselsubs_faq_corpus.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                records.append({k: r.get(k, "") for k in ("chunk_id", "title", "text")})

    queries = ["faq_1372", "1372", "FAQ_1372", " 1372 ", "faq_137", "591", "faq_", "der_", "periscope", "1944"]
    script = code + """
const records = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = {};
for (const q of %s) out[q] = searchRecords(records, q.trim().toLowerCase()).map(e => e.chunk_id);
console.log(JSON.stringify(out));
""" % json.dumps(queries)
    run = subprocess.run(["node", "-e", script], input=json.dumps(records), capture_output=True, text=True)
    if run.returncode != 0:
        print("  FAIL  node could not run matchesSearch()", run.stderr[:300])
        sys.exit(1)
    hits = json.loads(run.stdout)
    ids = [r["chunk_id"] for r in records]

    check("faq_1372 finds exactly faq_1372", hits["faq_1372"] == ["faq_1372"], str(hits["faq_1372"]))
    check("a bare 1372 finds exactly faq_1372", hits["1372"] == ["faq_1372"], str(hits["1372"]))
    check("upper case and spaces are ignored",
          hits["FAQ_1372"] == ["faq_1372"] and hits[" 1372 "] == ["faq_1372"])
    want_137 = sorted(i for i in ids if i.startswith("faq_137"))
    check("a partial ID lists the IDs that start with it", sorted(hits["faq_137"]) == want_137,
          f"{len(hits['faq_137'])} vs {len(want_137)}")
    text_591 = [r["chunk_id"] for r in records if "591" in (r["title"] + r["text"]) and r["chunk_id"] != "faq_591"]
    check("a bare number does not also list answers whose text contains it",
          hits["591"] == ["faq_591"], f"{hits['591']} (text matches it skipped: {len(text_591)})")
    check("faq_ lists every faq_ record", len(hits["faq_"]) == sum(i.startswith("faq_") for i in ids))
    check("der_ lists only der_ records", all(i.startswith("der_") for i in hits["der_"]))
    check("word search still searches titles and answers", len(hits["periscope"]) > 0)
    want_1944 = sorted(r["chunk_id"] for r in records if "1944" in (r["title"] + " " + r["text"] + " " + r["chunk_id"]).lower())
    check("a number that is no record's ID, like a year, searches the text",
          "1944" not in [p for i in ids for p in i.split("_")] and want_1944 and sorted(hits["1944"]) == want_1944,
          f"{len(hits['1944'])} vs {len(want_1944)}")

    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
