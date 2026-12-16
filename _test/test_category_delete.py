#!/usr/bin/env python3
"""A category can be deleted only when it is empty, and the refusal says how many.

Irving, 16 December 2026: deleting a category used to blank the category on
every record in it, and no Trash can undo that.

    python3 _test/test_category_delete.py
"""
import base64
import json
import os
import shutil
import sys
import tempfile

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    root = tempfile.mkdtemp(prefix="catdelete-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient
    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}
    corpus = os.path.join(corpora, "dieselsubs_faq_corpus.jsonl")

    def titles():
        return [c.get("title") for c in m._get_category_records()]

    client.post("/admin/faq-categories", json={"title": "Delete Test Category"}, headers=auth)
    for n in range(3):
        client.post("/admin/faq", json={"title": f"Category delete test {n}", "text": "<p>Test only.</p>",
                                        "category": "Delete Test Category", "draft": n == 2}, headers=auth)
    with open(corpus, "rb") as fh:
        before = fh.read()

    r = client.request("DELETE", "/admin/faq-categories", json={"title": "Delete Test Category"}, headers=auth)
    detail = r.json().get("detail", "")
    check("a category with records is refused (409)", r.status_code == 409, r.status_code)
    check("the refusal says how many, drafts included", "3 records" in detail, detail)
    with open(corpus, "rb") as fh:
        check("and no record is touched", fh.read() == before)
    check("and the category stays", "Delete Test Category" in titles())

    one = next(e for e in m.FAQ_ALL if e.get("category") == "Delete Test Category" and not e.get("draft"))
    real = next(c for c in titles() if c and c != "Delete Test Category")
    for e in [e for e in m.FAQ_ALL if e.get("category") == "Delete Test Category"]:
        if e is not one:
            r = client.put(f"/admin/faq/{e['chunk_id']}", json={"title": e["title"], "text": e["text"], "category": real},
                           headers=auth)
            assert r.status_code == 200, r.text
    r = client.request("DELETE", "/admin/faq-categories", json={"title": "Delete Test Category"}, headers=auth)
    check("one record left: '1 record', singular", r.status_code == 409 and "1 record." in r.json().get("detail", ""),
          r.json())
    r = client.put(f"/admin/faq/{one['chunk_id']}", json={"title": one["title"], "text": one["text"], "category": real},
                   headers=auth)
    assert r.status_code == 200, r.text

    r = client.request("DELETE", "/admin/faq-categories", json={"title": "Delete Test Category"}, headers=auth)
    check("an empty category deletes", r.status_code == 200 and "Delete Test Category" not in titles(), r.status_code)
    r = client.request("DELETE", "/admin/faq-categories", json={"title": "No Such Category"}, headers=auth)
    check("an unknown category is 404, as before", r.status_code == 404, r.status_code)

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
