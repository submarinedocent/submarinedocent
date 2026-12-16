#!/usr/bin/env python3
"""Deleting a FAQ moves it to a trash; it can be restored, whole, for 30 days.

Irving, 16 December 2026, after 30 records were deleted on 15 December.

    python3 _test/test_faq_trash.py

Runs against a temporary copy of the real corpora. It writes, so it must never
be pointed at corpora/ itself.
"""
import base64
import datetime
import json
import os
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
    root = tempfile.mkdtemp(prefix="faqtrash-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    sys.path.insert(0, REPO)
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient

    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}
    test = {"X-SubDocent-Test": "1"}
    corpus_path = os.path.join(corpora, "dieselsubs_faq_corpus.jsonl")

    def stored(chunk_id):
        with open(corpus_path) as fh:
            for line in fh:
                rec = json.loads(line)
                if rec["chunk_id"] == chunk_id:
                    return rec
        return None

    def trash_file():
        if not os.path.exists(m.FAQ_TRASH_PATH):
            return []
        with open(m.FAQ_TRASH_PATH) as fh:
            return [json.loads(l) for l in fh if l.strip()]

    def public_ids():
        return {f["id"] for g in client.get("/api/faqs").json() for f in g["faqs"]}

    check("the trash sits beside the FAQ corpus",
          os.path.dirname(m.FAQ_TRASH_PATH) == os.path.dirname(m.FAQ_PATH), m.FAQ_TRASH_PATH)

    # A record carrying provenance: the field a rights question reads.
    target = next((e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and e.get("original_source")),
                  next(e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_")))
    cid = target["chunk_id"]
    original = json.loads(json.dumps(stored(cid)))

    r = client.delete(f"/admin/faq/{cid}", headers=auth)
    in_trash = next((e for e in trash_file() if e["chunk_id"] == cid), None)
    check("delete moves the record to the trash", r.status_code == 200 and stored(cid) is None and in_trash,
          r.text[:120])
    check("the trash keeps every field, with the deletion time (and who deleted it) added",
          in_trash and {k: v for k, v in in_trash.items() if k not in ("deleted_at", "deleted_by")} == original
          and in_trash.get("deleted_at"))
    check("a trashed record is off the public list", cid not in public_ids())
    body = {"question_text": target["title"], "compartment_id": "", "playhead_time_ms": 0, "faq_id": cid}
    check("/ask by record id does not answer from the trash",
          client.post("/ask", json=body, headers=test).json().get("faq_id") != cid)

    listing = client.get("/admin/faq-trash", headers=auth).json()
    row = next((t for t in listing if t["chunk_id"] == cid), {})
    check("the editor's trash list shows it with 30 days left", row.get("days_left") == 30
          and row.get("id_in_use") is False, json.dumps(row)[:160])

    highest = max(int(e["chunk_id"].split("_")[1]) for e in m.FAQ_ALL
                  if e["chunk_id"].startswith("faq_") and e["chunk_id"].split("_")[1].isdigit())
    top_id = f"faq_{highest}"
    client.delete(f"/admin/faq/{top_id}", headers=auth)
    r = client.post("/admin/faq", json={"title": "Trash test new record", "text": "<p>Test only.</p>",
                                        "category": target.get("category", "")}, headers=auth)
    new_id = r.json().get("chunk_id")
    check("a new record never takes a trashed ID", new_id == f"faq_{highest + 1}", f"got {new_id}")

    r = client.post(f"/admin/faq-trash/{cid}/restore", headers=auth)
    check("restore puts the record back exactly as it was, with its ID",
          r.status_code == 200 and stored(cid) == original, r.text[:120])
    check("restored, it is public again and gone from the trash",
          cid in public_ids() and all(e["chunk_id"] != cid for e in trash_file()))

    r = client.post(f"/admin/faq-trash/{cid}/restore", headers=auth)
    check("restoring something not in the trash is refused", r.status_code == 404, f"got {r.status_code}")

    # Another record now holds the trashed ID: restore must refuse and lose nothing.
    m.FAQ_ALL.append({"chunk_id": top_id, "title": "Impostor", "text": "<p>x</p>"})
    r = client.post(f"/admin/faq-trash/{top_id}/restore", headers=auth)
    check("restore is refused while the ID is in use, and the record stays in the trash",
          r.status_code == 409 and any(e["chunk_id"] == top_id for e in trash_file()), f"got {r.status_code}")
    m.FAQ_ALL.pop()

    old = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=31)
    entries = trash_file() + [{"chunk_id": "faq_999999", "title": "Old", "text": "<p>x</p>",
                               "deleted_at": old.isoformat(timespec="seconds")}]
    with open(m.FAQ_TRASH_PATH, "w") as fh:
        fh.write("".join(json.dumps(e) + "\n" for e in entries))
    listing = client.get("/admin/faq-trash", headers=auth).json()
    check("after 30 days a record leaves the trash",
          all(t["chunk_id"] != "faq_999999" for t in listing)
          and all(e["chunk_id"] != "faq_999999" for e in trash_file()))
    check("younger records stay", any(t["chunk_id"] == top_id for t in listing))

    r = client.get("/admin/faq-trash")
    check("the trash needs the admin login", r.status_code in (401, 503), f"got {r.status_code}")

    # 30 deleted in a row, as on 15 December, then all restored. Records with
    # phrasings and videos first, since those are what a reload loses.
    def richness(e):
        return (bool(e.get("phrasings")), bool(e.get("video_id")), bool(e.get("original_source")))
    pool = [e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and not e.get("draft")]
    batch = [e["chunk_id"] for e in sorted(pool, key=richness, reverse=True)[:30]]
    before = {c: stored(c) for c in batch}
    public_before = {f["id"]: f for g in client.get("/api/faqs").json() for f in g["faqs"] if f["id"] in batch}
    print(f"  (batch: {len(batch)} records, {sum(1 for c in batch if before[c].get('video_id'))} with a video, "
          f"{sum(1 for c in batch if before[c].get('phrasings'))} with phrasings)")
    codes = [client.delete(f"/admin/faq/{c}", headers=auth).status_code for c in batch]
    trashed = {e["chunk_id"] for e in trash_file()}
    check("30 deletes in a row all land in the trash", codes == [200] * 30 and set(batch) <= trashed
          and not any(stored(c) for c in batch))
    codes = [client.post(f"/admin/faq-trash/{c}/restore", headers=auth).status_code for c in batch]
    check("all 30 restore", codes == [200] * 30, str(codes))
    check("all 30 come back field for field: phrasings, videos, provenance",
          all(stored(c) == before[c] for c in batch),
          str([c for c in batch if stored(c) != before[c]][:5]))
    public_after = {f["id"]: f for g in client.get("/api/faqs").json() for f in g["faqs"] if f["id"] in batch}
    check("the public FAQ list shows all 30 exactly as before, videos included", public_after == public_before)
    check("the trash no longer holds any of them", not (set(batch) & {e["chunk_id"] for e in trash_file()}))

    r = client.post("/admin/import-sql", headers=auth, files={"sql_file": ("x.sql", b"-- x")})
    check("no route replaces the corpus from an uploaded SQL dump", r.status_code in (404, 405), f"got {r.status_code}")

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
