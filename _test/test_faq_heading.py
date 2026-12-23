#!/usr/bin/env python3
"""A record's heading groups it on its boat's pages, and nothing else.

heading is optional, one per record, set in the FAQ editor.  The museum page
and the FAQ page's ?boat= view group a boat's records under their headings
(web/faq-headings.js).  Retrieval never reads it.

    python3 _test/test_faq_heading.py

Runs against a temporary copy of the real corpora. It writes, so it must never
be pointed at corpora/ itself.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def grouping_checks():
    """The shared grouping script, run in Node exactly as the pages load it."""
    script = r"""
      global.window = {};
      require(process.argv[1]);
      const G = window.FaqHeadings;
      const f = (id, o, h) => ({ id, display_order: o, heading: h });
      const out = {
        none: G.group([f('faq_1', 1, ''), f('faq_2', null, null)]),
        mixed: G.group([f('faq_5', null, ''), f('faq_3', null, 'The  Rescue'), f('faq_9', null, 'the rescue'),
                        f('faq_1', null, 'Patrols'), f('faq_7', 2, 'After the war')])
                 .map(g => [g.heading, g.faqs.map(x => x.id)]),
        ordered: G.group([f('faq_1', 30, 'the boat  herself'), f('faq_5', null, 'War Patrols'),
                          f('faq_9', null, 'Building and naming'), f('faq_2', null, 'Typo heading'),
                          f('faq_3', null, '')],
                         ['Building and naming', 'War patrols', 'The boat herself'])
                   .map(g => [g.heading, g.faqs.map(x => x.id)]),
        unlisted: [G.isUnlisted('war  patrols', ['War patrols']), G.isUnlisted('War patrol', ['War patrols']),
                   G.isUnlisted('Anything', []), G.isUnlisted('', ['War patrols'])],
      };
      console.log(JSON.stringify(out));
    """
    try:
        r = subprocess.run(["node", "-e", script, os.path.join(REPO, "web", "faq-headings.js")],
                           capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        print("  SKIP  grouping script (node not installed)")
        return
    check("grouping script runs", r.returncode == 0, r.stderr[:200])
    if r.returncode:
        return
    out = json.loads(r.stdout)
    check("no headings: the page keeps its old layout", out["none"] is None, str(out["none"]))
    want = [["After the war", ["faq_7"]], ["Patrols", ["faq_1"]],
            ["The Rescue", ["faq_3", "faq_9"]], ["Other questions", ["faq_5"]]]
    check("headings differing in capitals or spacing are one; ordered by display order, "
          "then record number; unheaded last", out["mixed"] == want, json.dumps(out["mixed"]))
    want = [["Building and naming", ["faq_9"]], ["War patrols", ["faq_5"]], ["The boat herself", ["faq_1"]],
            ["Typo heading", ["faq_2"]], ["Other questions", ["faq_3"]]]
    check("a boat's heading_order comes first, in its own wording; unlisted headings next; "
          "Other questions last", out["ordered"] == want, json.dumps(out["ordered"]))
    check("the editor's note flags only a heading missing from a non-empty list",
          out["unlisted"] == [False, True, False, False], json.dumps(out["unlisted"]))


def main():
    grouping_checks()

    root = tempfile.mkdtemp(prefix="faqheading-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    sys.path.insert(0, REPO)
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient

    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}

    def stored(chunk_id):
        with open(os.path.join(corpora, "dieselsubs_faq_corpus.jsonl")) as fh:
            for line in fh:
                rec = json.loads(line)
                if rec["chunk_id"] == chunk_id:
                    return rec
        return None

    target = next(e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and e.get("boat") == "SS-383")
    cid = target["chunk_id"]
    before = dict(stored(cid))

    r = client.put(f"/admin/faq/{cid}", json={"heading": "  The   rescue "}, headers=auth)
    rec = stored(cid) or {}
    check("heading saved with spacing tidied, capitals kept", r.status_code == 200 and rec.get("heading") == "The rescue",
          f"{r.status_code} {rec.get('heading')!r}")
    # updated_by and updated_at record who saved it (separate logins); they are
    # bookkeeping, not the record's content.
    check("saving a heading changes no other field",
          {k: v for k, v in rec.items() if k not in ("heading", "updated_by", "updated_at")}
          == {k: v for k, v in before.items() if k not in ("heading", "updated_by", "updated_at")},
          "other fields changed")

    r = client.put(f"/admin/faq/{cid}", json={"title": target["title"], "text": target["text"]}, headers=auth)
    check("a save without the field keeps the heading", (stored(cid) or {}).get("heading") == "The rescue")

    row = client.get(f"/admin/faq/{cid}", headers=auth).json()
    check("editor receives the heading", row.get("heading") == "The rescue", str(row.get("heading")))

    pub = [f for g in client.get("/api/faqs?boat=SS-383").json() for f in g["faqs"]]
    mine = next((f for f in pub if f["id"] == cid), {})
    check("public list carries the heading", mine.get("heading") == "The rescue", str(mine.get("heading")))
    check("every public record carries the key",
          all("heading" in f for g in client.get("/api/faqs").json() for f in g["faqs"]))

    r = client.put(f"/admin/faq/{cid}", json={"heading": "x" * 81}, headers=auth)
    check("a heading over 80 characters is refused", r.status_code == 400, f"got {r.status_code}")
    r = client.put(f"/admin/faq/{cid}", json={"heading": ["Patrols"]}, headers=auth)
    check("a heading that is not text is refused", r.status_code == 400, f"got {r.status_code}")
    check("a refused heading leaves the record as it was", (stored(cid) or {}).get("heading") == "The rescue")

    r = client.put(f"/admin/faq/{cid}", json={"heading": ""}, headers=auth)
    check("an empty heading removes the field", r.status_code == 200 and "heading" not in (stored(cid) or {}))

    r = client.post("/admin/faq", json={"title": "Heading test record", "text": "<p>x</p>",
                                        "category": target.get("category", ""), "boat": "SS-383",
                                        "heading": "Patrols"}, headers=auth)
    new_id = r.json().get("chunk_id")
    check("create carries the heading", r.status_code == 200 and (stored(new_id) or {}).get("heading") == "Patrols",
          f"{r.status_code} {r.text[:120]}")

    boats = {b["hull"]: b for b in client.get("/api/boats").json()}
    check("/api/boats gives Pampanito's heading order",
          boats.get("SS-383", {}).get("heading_order") == [
              "Building and the voyage to Hawaii", "First and second patrols", "Third patrol and the rescue",
              "Fourth to sixth patrols", "After the war", "The boat herself"],
          str(boats.get("SS-383", {}).get("heading_order")))
    check("a boat without a list gives an empty one", boats.get("SS-224", {}).get("heading_order") == [])

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
