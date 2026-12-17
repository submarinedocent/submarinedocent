#!/usr/bin/env python3
"""Draft, not public: a draft is kept from every public reader and stays editable.

New records start public, except for a boat under museum review (Cobia and
Bowfin from 16 December 2026, corpora/boats.jsonl) or a category whose title
names one, which start as drafts whatever the request says.

    python3 _test/test_faq_drafts.py

Runs against a temporary copy of the real corpora. It writes, so it must never
be pointed at corpora/ itself.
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
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    root = tempfile.mkdtemp(prefix="faqdrafts-")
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

    def stored(chunk_id):
        with open(os.path.join(corpora, "dieselsubs_faq_corpus.jsonl")) as fh:
            for line in fh:
                rec = json.loads(line)
                if rec["chunk_id"] == chunk_id:
                    return rec
        return None

    def public_ids(query=""):
        return {f["id"] for g in client.get("/api/faqs" + query).json() for f in g["faqs"]}

    def asked(question, faq_id=None):
        body = {"question_text": question, "compartment_id": "", "playhead_time_ms": 0}
        if faq_id:
            body["faq_id"] = faq_id
        return client.post("/ask", json=body, headers=test).json().get("faq_id")

    rules = client.get("/admin/faq-review-rules", headers=auth).json()
    check("Cobia and Bowfin are under museum review",
          sorted(b["hull"] for b in rules["boats"]) == ["SS-245", "SS-287"], json.dumps(rules))

    base_category = next(e.get("category") for e in m.FAQ_ALL
                         if e["chunk_id"].startswith("faq_") and e.get("category"))
    title = "What did the Cobia crew eat on a Zebrafish patrol?"
    r = client.post("/admin/faq", json={"title": title, "text": "<p>Zebrafish stew, test only.</p>",
                                        "category": base_category, "boat": "SS-245", "draft": False},
                    headers=auth)
    cobia_id = r.json().get("chunk_id")
    check("a new record about a boat under review is a draft, even when the request says public",
          r.status_code == 200 and (stored(cobia_id) or {}).get("draft") is True, r.text[:160])

    client.post("/admin/faq-categories", json={"title": "USS Bowfin Exhibits"}, headers=auth)
    r = client.post("/admin/faq", json={"title": "Where is the Bowfin torpedo display?",
                                        "text": "<p>Test only.</p>", "category": "USS Bowfin Exhibits"},
                    headers=auth)
    bowfin_id = r.json().get("chunk_id")
    check("the category alone is enough: no boat set, category names Bowfin",
          r.status_code == 200 and (stored(bowfin_id) or {}).get("draft") is True, r.text[:160])

    client.post("/admin/faq-categories", json={"title": "Cobiax Trivia"}, headers=auth)
    r = client.post("/admin/faq", json={"title": "Test whole-word match", "text": "<p>Test only.</p>",
                                        "category": "Cobiax Trivia"}, headers=auth)
    check("a category only containing the letters of a boat's name is not under review",
          "draft" not in (stored(r.json().get("chunk_id")) or {"draft": 1}))

    r = client.post("/admin/faq", json={"title": "Test ordinary new record", "text": "<p>Test only.</p>",
                                        "category": base_category, "boat": "SS-224"}, headers=auth)
    plain_id = r.json().get("chunk_id")
    check("an ordinary new record starts public", "draft" not in (stored(plain_id) or {"draft": 1})
          and plain_id in public_ids())

    for label, ids in (("/api/faqs", public_ids()), ("/api/faqs?boat=SS-245", public_ids("?boat=SS-245")),
                       ("/api/faqs?boat=SS-287", public_ids("?boat=SS-287"))):
        check(f"drafts absent from {label}", cobia_id not in ids and bowfin_id not in ids)
    check("/ask by search does not answer from a draft", asked(title) != cobia_id)
    check("/ask by record id falls back to search for a draft", asked(title, cobia_id) != cobia_id)

    rows = {r["chunk_id"]: r for r in client.get("/admin/faqs", headers=auth).json()}
    check("the editor lists drafts, marked", rows.get(cobia_id, {}).get("draft") is True
          and rows.get(plain_id, {}).get("draft") is False)

    r = client.put(f"/admin/faq/{cobia_id}", json={"title": title, "text": "<p>Zebrafish stew, edited.</p>"},
                   headers=auth)
    check("a draft can be edited and stays a draft",
          r.status_code == 200 and (stored(cobia_id) or {}).get("draft") is True
          and "edited" in (stored(cobia_id) or {}).get("text", ""))

    r = client.put(f"/admin/faq/{cobia_id}", json={"draft": "no"}, headers=auth)
    check("a draft flag that is not true or false is refused", r.status_code == 400, f"got {r.status_code}")

    r = client.put(f"/admin/faq/{cobia_id}", json={"draft": False}, headers=auth)
    check("unticking publishes it with the same ID",
          r.status_code == 200 and "draft" not in (stored(cobia_id) or {})
          and cobia_id in public_ids() and asked(title, cobia_id) == cobia_id)

    r = client.put(f"/admin/faq/{plain_id}", json={"draft": True}, headers=auth)
    check("ticking takes a public record off the site", plain_id not in public_ids())

    # Accepting a der_ draft makes a new faq_ record: the review rule applies.
    for boat, want_draft in (("SS-245", True), ("", False)):
        der_id = f"der_trashtest_{boat or 'none'}"
        # Tagged after it was made, as an older draft or one retagged later would be:
        # create alone would already have marked it.
        client.post("/admin/faq", json={"chunk_id": der_id, "title": f"Accept test {boat or 'none'}",
                                        "text": "<p>Test only.</p>"}, headers=auth)
        if boat:
            client.put(f"/admin/faq/{der_id}", json={"boat": boat}, headers=auth)
        new_id = client.post(f"/admin/faq/{der_id}/accept", json={}, headers=auth).json().get("new_id")
        rec = stored(new_id) or {}
        label = ("an accepted draft about a boat under review stays a draft" if want_draft
                 else "an ordinary accepted draft is public")
        check(label, bool(new_id) and (rec.get("draft") is True) == want_draft
              and (new_id in public_ids()) != want_draft, f"{new_id} {rec.get('draft')}")

    import importlib.util
    spec = importlib.util.spec_from_file_location("refresh_seed", os.path.join(REPO, "scripts", "refresh_seed.py"))
    rs = importlib.util.module_from_spec(spec); spec.loader.exec_module(rs)
    out, _ = rs.transform("dieselsubs_faq_corpus.jsonl",
                          [{"chunk_id": "faq_1", "title": "a"}, {"chunk_id": "faq_2", "title": "b", "draft": True},
                           {"chunk_id": "faq_3", "title": "c", "draft": False}, {"chunk_id": "der_4", "title": "d"}])
    check("the public seed refresh leaves drafts out", [r["chunk_id"] for r in out] == ["faq_1", "faq_3"], out)
    check("the trash never enters the public seed", "faq_trash.jsonl" in rs.NEVER_SEED)

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
