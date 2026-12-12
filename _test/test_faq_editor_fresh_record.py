#!/usr/bin/env python3
"""The FAQ editor opens a record as it stands now, not as the page first saw it.

The editor loads every record once, when the page opens, and each save sends
every field.  A tab left open since before someone else's change used to save
the old values back over it: a category move could be undone by an unrelated
text edit.  The editor now fetches the record from GET /admin/faq/{id} each
time one is opened.  A record with no category opens on the blank choice and
stays uncategorized when saved.

    python3 _test/test_faq_editor_fresh_record.py

Runs against a temporary copy of the real corpora. It writes, so it must never
be pointed at corpora/ itself.
"""
import base64
import os
import re
import shutil
import sys
import tempfile

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    root = tempfile.mkdtemp(prefix="freshrecord-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    sys.path.insert(0, REPO)
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient

    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}

    target = next(e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and e.get("category"))
    cid = target["chunk_id"]
    old_category = target["category"]
    other = next(c for c in sorted({e.get("category") for e in m.FAQ_ALL if e.get("category")}) if c != old_category)

    r = client.get(f"/admin/faq/{cid}")
    check("one-record read needs the admin login", r.status_code == 401, f"got {r.status_code}")

    r = client.get(f"/admin/faq/{cid}", headers=auth)
    listed = next(x for x in client.get("/admin/faqs", headers=auth).json() if x["chunk_id"] == cid)
    check("one-record read returns what the list returns", r.status_code == 200 and r.json() == listed,
          f"{r.status_code}")

    r = client.get("/admin/faq/faq_does_not_exist", headers=auth)
    check("unknown record is a 404", r.status_code == 404, f"got {r.status_code}")

    # Someone else moves the record after this tab loaded its list.
    stale = listed
    r = client.put(f"/admin/faq/{cid}", json={"category": other}, headers=auth)
    check("category move saved", r.status_code == 200, f"got {r.status_code}")
    fresh = client.get(f"/admin/faq/{cid}", headers=auth).json()
    check("reopening shows the move, not the tab's old copy",
          fresh["category"] == other and stale["category"] == old_category, fresh["category"])

    # Saving from the reopened record (as the editor does: every field) keeps the move.
    body = {k: fresh[k] for k in ("title", "text", "category", "boat", "phrasings")}
    body["text"] = fresh["text"] + " "
    client.put(f"/admin/faq/{cid}", json=body, headers=auth)
    check("a save from the reopened record keeps the move",
          client.get(f"/admin/faq/{cid}", headers=auth).json()["category"] == other)

    # The blank choice: an empty category is stored as empty.
    r = client.put(f"/admin/faq/{cid}", json={"category": ""}, headers=auth)
    check("an empty category stays empty",
          r.status_code == 200 and client.get(f"/admin/faq/{cid}", headers=auth).json()["category"] == "")

    page = open(os.path.join(REPO, "web", "faq_editor.html"), encoding="utf-8").read()
    select = page[page.index("async function selectEntry"):]
    select = select[:select.index("\n    }\n")]
    check("the editor fetches the record each time one is opened",
          "/admin/faq/${encodeURIComponent(e.chunk_id)}" in select and "renderEdit(fresh." in select)
    check("the category box offers a blank choice first",
          re.search(r"const catOpts = '<option value=\"\">", page) is not None)

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
