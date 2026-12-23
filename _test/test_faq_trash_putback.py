#!/usr/bin/env python3
"""Records deleted before the Trash existed come back with their own IDs,
hidden until one ordinary save gives them their new text.

Irving, 16 December 2026: reuse the old numbers where the new entry answers
the same question; visitors must not see the old text partway through.

    python3 _test/test_faq_trash_putback.py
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
    root = tempfile.mkdtemp(prefix="putback-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient
    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}

    def public_ids():
        return {f["id"] for g in client.get("/api/faqs").json() for f in g["faqs"]}

    def ask(cid, title):
        return client.post("/ask", json={"question_text": title, "compartment_id": "", "playhead_time_ms": 0,
                                         "faq_id": cid}, headers={"X-SubDocent-Test": "1"}).json()

    # Three records deleted the old way, with no Trash: gone from the corpus.
    # Mid-range numbers, as faq_1334-1364 sit below the highest on the site.
    pool = sorted((e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and not e.get("draft")
                   and e["chunk_id"].split("_")[1].isdigit()), key=lambda e: int(e["chunk_id"].split("_")[1]))
    mid = len(pool) // 2
    saved = [json.loads(json.dumps(e)) for e in pool[mid:mid + 3]]
    ids = [e["chunk_id"] for e in saved]
    with m._faq_write_lock:
        m.FAQ_ALL[:] = [e for e in m.FAQ_ALL if e["chunk_id"] not in ids]
        m._save_faq_corpus()
    trash_before = list(m._trash_load())

    def put(records):
        return client.post("/admin/faq-trash", json={"records": records}, headers=auth)

    live = next(e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and e["chunk_id"] not in ids)
    r = put([saved[0], dict(live)])
    check("an ID still on the site is refused, and nothing is added (all or nothing)",
          r.status_code == 409 and m._trash_load() == trash_before, r.status_code)
    r = put([dict(saved[0], chunk_id="faq_999999")])
    check("an ID never issued is refused", r.status_code == 400, r.status_code)
    r = put([dict(saved[0], chunk_id="der_test_1")])
    check("only faq_ records", r.status_code == 400, r.status_code)
    r = put([dict(saved[0], text="")])
    check("title and text are required", r.status_code == 400, r.status_code)
    r = client.post("/admin/faq-trash", json={"records": saved})
    check("it needs the admin login", r.status_code in (401, 503), r.status_code)

    r = put(saved)
    check("the saved copies go into the Trash", r.status_code == 200 and r.json()["chunk_ids"] == ids, r.text[:200])
    r = put(saved[:1])
    check("putting one back twice is refused", r.status_code == 409, r.status_code)
    rows = {t["chunk_id"]: t for t in client.get("/admin/faq-trash", headers=auth).json()}
    check("the editor's Trash lists them", all(c in rows for c in ids))
    r = client.post("/admin/faq", json={"title": "Put-back test new record", "text": "<p>Test only.</p>"},
                    headers=auth)
    check("a new record still never takes one of their numbers", r.json().get("chunk_id") not in ids, r.json())

    target, old = ids[0], saved[0]
    r = client.post(f"/admin/faq-trash/{target}/restore", headers=auth)
    rec = next((e for e in m.FAQ_ALL if e["chunk_id"] == target), {})
    check("restore brings it back with its own ID, as a draft", r.status_code == 200 and rec.get("draft") is True)
    check("hidden: not on the FAQ list", target not in public_ids())
    check("hidden: Ask the Docent does not answer from it", ask(target, old["title"]).get("faq_id") != target)

    new_text = "<p>New text from the editor's file, test only.</p>"
    r = client.put(f"/admin/faq/{target}", json={"title": old["title"], "text": new_text, "heading": "The crew",
                                                 "phrasings": ["put back test wording"], "draft": False},
                   headers=auth)
    rec = next(e for e in m.FAQ_ALL if e["chunk_id"] == target)
    check("one ordinary save sets the new text and publishes it",
          r.status_code == 200 and "draft" not in rec and rec["text"] == new_text and target in public_ids())
    page = json.dumps(client.get("/api/faqs").json())
    check("the public list shows only the new text", "New text from the editor" in page
          and m._normalize_faq_html(old["text"])[:60] not in page)
    check("the record keeps its other saved fields", all(rec.get(k) == old.get(k) for k in
                                                         ("chunk_id", "source", "doc_type", "category")))

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
