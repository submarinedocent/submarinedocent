#!/usr/bin/env python3
"""Museum visit links, partner fields, own hostnames, credit and the report.

The Cobia showcase (11 December 2026): a museum record carries its partner
status, brand, hostnames and visit links; /go/{museum}/{key} counts a click and
redirects only to an address on the record; a museum's own hostname serves its
page at / and has no admin; an FAQ can carry a credit line; a draft under the
museum's prefix answers nobody; and the monthly report reads the logs.

    python3 _test/test_museum_visit.py

Runs against a temporary copy of the real corpora, with the question and click
logs pointed at temporary files.  It writes, so it must never be pointed at
corpora/ itself.
"""
import base64
import csv
import io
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


def lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        return [json.loads(x) for x in fh if x.strip()]


def main():
    root = tempfile.mkdtemp(prefix="museumvisit-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_USERNAME"] = "t"
    os.environ["ADMIN_PASSWORD"] = "t"
    m = load_app(copy=corpora)
    m.ASK_LOG_PATH = os.path.join(root, "ask_log.jsonl")
    m.VISIT_CLICKS_PATH = os.path.join(root, "visit_clicks.jsonl")
    from fastapi.testclient import TestClient

    client = TestClient(m.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"t:t").decode()}
    test = {"X-SubDocent-Test": "1"}

    museums = m._load_museums()
    target = next(x for x in museums if not x.get("slug"))
    other = next(x for x in museums if x.get("slug"))
    mid, oid = int(target["id"]), int(other["id"])

    def stored(museum_id=mid):
        with open(os.path.join(corpora, "museums.jsonl")) as fh:
            for line in fh:
                row = json.loads(line)
                if int(row.get("id") or 0) == museum_id:
                    return row
        return None

    # ── Part 1: fields ──
    good = {
        "slug": "testboat",
        "museum_name": "Test Maritime Museum",
        "partner_status": "partner",
        "partner_since": "2026-12-10",
        "brand": {},
        "hosts": ["testboat.example.org"],
        "visit": {
            "tickets_url": "https://museum.example.org/tickets",
            "hours_url": "https://museum.example.org/hours",
            "plan_url": "https://museum.example.org/plan",
            "donate_url": "https://museum.example.org/donate",
            "membership_url": "",
            "address": "1 Pier Road, Port, ST 00000",
            "phone": "(555) 010-0000",
            "links": [{"label": "Stay overnight", "url": "https://museum.example.org/stay"}],
        },
    }
    r = client.put(f"/admin/museums/{mid}", json=good, headers=auth)
    check("valid visit and partner fields accepted", r.status_code == 200, f"got {r.status_code} {r.text[:200]}")
    row = stored()
    check("fields written", row.get("partner_status") == "partner" and row.get("hosts") == ["testboat.example.org"]
          and row["visit"]["tickets_url"].endswith("/tickets") and row["visit"]["links"][0]["label"] == "Stay overnight")
    check("empty brand stored empty", row.get("brand") == {})

    before = json.dumps(stored(), sort_keys=True)
    bad = [
        ("http visit link", {"visit": {"tickets_url": "http://museum.example.org/t"}}),
        ("javascript visit link", {"visit": {"donate_url": "javascript:alert(1)"}}),
        ("five extra links", {"visit": {"links": [{"label": f"L{i}", "url": "https://x.example.org"} for i in range(5)]}}),
        ("link without label", {"visit": {"links": [{"url": "https://x.example.org"}]}}),
        ("unknown partner status", {"partner_status": "sponsor"}),
        ("partner_since not a date", {"partner_since": "10 December 2026"}),
        ("low-contrast accent", {"brand": {"accent_color": "#333333"}}),
        ("accent not a colour", {"brand": {"accent_color": "yellow"}}),
        ("logo from http", {"brand": {"logo_url": "http://x.example.org/logo.png", "logo_alt": "x"}}),
        ("logo without alt", {"brand": {"logo_url": "https://x.example.org/logo.png"}}),
        ("four hosts", {"hosts": ["a.example.org", "b.example.org", "c.example.org", "d.example.org"]}),
        ("host with a scheme", {"hosts": ["https://testboat.example.org"]}),
        ("the main site as a host", {"hosts": ["submarinedocent.org"]}),
    ]
    for label, body in bad:
        r = client.put(f"/admin/museums/{mid}", json=body, headers=auth)
        check(f"refused: {label}", r.status_code == 400, f"got {r.status_code}")
    r = client.put(f"/admin/museums/{oid}", json={"hosts": ["testboat.example.org"]}, headers=auth)
    check("a host already used by another museum is a 409", r.status_code == 409, f"got {r.status_code}")
    check("refused writes left the museum unchanged", json.dumps(stored(), sort_keys=True) == before)
    r = client.put(f"/admin/museums/{mid}", json={"brand": {"accent_color": "#FFC107"}}, headers=auth)
    check("a readable accent is accepted and lowercased", r.status_code == 200
          and stored()["brand"].get("accent_color") == "#ffc107", r.text[:200])
    client.put(f"/admin/museums/{mid}", json={"brand": {}}, headers=auth)

    # ── The editor's website field (11 Dec 2026) ──
    r = client.post("/admin/museums", json={"name": "USS Test Create", "website": "https://create.example.org"}, headers=auth)
    check("a new museum keeps its website", r.status_code == 200 and r.json()["museum"].get("website") == "https://create.example.org",
          r.text[:200])
    r = client.post("/admin/museums", json={"name": "USS Test Bad", "website": "javascript:alert(1)"}, headers=auth)
    check("a new museum's website must be a web link", r.status_code == 400)
    editor = open(os.path.join(REPO, "web", "edit_museums.html"), encoding="utf-8").read()
    check("the editor sends website, not url", "website:     document.getElementById('f-url')" in editor
          and "url:         document.getElementById('f-url')" not in editor)

    # ── Part 2: /go ──
    r = client.get(f"/go/{mid}/tickets", headers=test, follow_redirects=False)
    check("/go redirects to the tickets page", r.status_code == 302
          and r.headers.get("location") == "https://museum.example.org/tickets", f"{r.status_code} {r.headers.get('location')}")
    check("a click with the test header is not counted", lines(m.VISIT_CLICKS_PATH) == [])
    r = client.get(f"/go/{mid}/tickets", follow_redirects=False)
    clicks = lines(m.VISIT_CLICKS_PATH)
    check("a visitor click is counted once", r.status_code == 302 and len(clicks) == 1)
    check("the click line holds only museum, key and date",
          clicks and sorted(clicks[0]) == ["date", "key", "museum_id"] and clicks[0]["key"] == "tickets", str(clicks))
    r = client.get(f"/go/{mid}/link1", headers=test, follow_redirects=False)
    check("/go link1 resolves the first extra link", r.headers.get("location") == "https://museum.example.org/stay")
    r = client.get(f"/go/{mid}/tickets?url=https://example.com", headers=test, follow_redirects=False)
    check("a url in the request is never followed", r.headers.get("location") == "https://museum.example.org/tickets")
    for path, label in ((f"/go/{mid}/nonsense", "unknown key"), (f"/go/9999/tickets", "unknown museum"),
                        (f"/go/{mid}/membership", "empty url"), (f"/go/{mid}/link2", "missing link")):
        r = client.get(path, headers=test, follow_redirects=False)
        check(f"/go 404: {label}", r.status_code == 404, f"got {r.status_code}")
    check("404s are not counted", len(lines(m.VISIT_CLICKS_PATH)) == 1)

    # ── Part 3: the museum's own hostname ──
    host = {"host": "testboat.example.org"}
    r = client.get("/api/museums/by-host", headers=host)
    check("by-host names the museum on its host", r.status_code == 200 and r.json().get("museum_id") == mid, r.text[:200])
    r = client.get("/api/museums/by-host")
    check("by-host answers null elsewhere", r.status_code == 200 and r.json().get("museum_id") is None, r.text[:200])
    r = client.get("/", headers=host, follow_redirects=False)
    check("/ on the museum host serves the museum page, not a redirect",
          r.status_code == 200 and "museums.html" not in r.headers.get("location", "") and "<html" in r.text.lower())
    check("the page carries the canonical link to the museum host",
          '<link rel="canonical" href="https://testboat.example.org/">' in r.text)
    r = client.get("/", follow_redirects=False)
    check("/ on the main site still redirects", r.status_code in (302, 307))
    for path in ("/admin/faqs", "/web/edit.html", "/web/edit_museums.html", "/admin/museum_pages", "/admin/backup"):
        r = client.get(path, headers={**host, **auth}, follow_redirects=False)
        check(f"admin 404 on the museum host: {path}", r.status_code == 404, f"got {r.status_code}")
    r = client.get("/admin/faqs", headers=auth)
    check("admin still works on the main site", r.status_code == 200)
    r = client.get("/web/faqs.html", headers=host)
    check("public pages work on the museum host", r.status_code == 200)
    r = client.get("/api/museums/by-host", headers={"x-forwarded-host": "testboat.example.org"})
    check("the forwarded host is honoured", r.json().get("museum_id") == mid)

    # ── Part 4: drafts under the museum's prefix, and credit ──
    draft = {"chunk_id": "testboat_001", "title": "What colour is the test boat's periscope?",
             "text": "<p>Bright orange, for the test.</p>", "category": "Boat Histories",
             "museum_id": str(mid), "source": "A source line, https://example.org/source"}
    r = client.post("/admin/faq", json=draft, headers=auth)
    check("a draft loads under the museum's slug prefix", r.status_code == 200, r.text[:200])
    r = client.post("/ask", json={"question_text": draft["title"], "museum_id": str(mid)}, headers=test)
    data = r.json()
    cited = [c.get("chunk_id") for c in data.get("citations") or []]
    check("the draft does not answer before acceptance",
          "testboat_001" not in cited and data.get("faq_id") != "testboat_001", str(cited))
    r = client.post("/admin/faq/testboat_001/accept", json={"accepted_by": "Test"}, headers=auth)
    new_id = (r.json() or {}).get("new_id", "")
    check("the draft accepts to a faq_ id", r.status_code == 200 and new_id.startswith("faq_"), r.text[:200])
    rec = next(e for e in m.FAQ_ALL if e.get("chunk_id") == new_id)
    check("acceptance keeps the source as original_source", rec.get("original_source") == draft["source"])
    r = client.put(f"/admin/faq/{new_id}", json={"credit": "Reviewed by the Test Maritime Museum."}, headers=auth)
    check("credit is stored", r.status_code == 200 and rec.get("credit") == "Reviewed by the Test Maritime Museum.")
    r = client.put(f"/admin/faq/{new_id}", json={"credit": "<b>x</b>"}, headers=auth)
    check("credit is plain text", r.status_code == 400)
    r = client.put(f"/admin/faq/{new_id}", json={"title": rec["title"]}, headers=auth)
    check("a save without credit keeps it", rec.get("credit") == "Reviewed by the Test Maritime Museum.")
    faqs = [f for g in client.get(f"/api/faqs?museum_id={mid}").json() for f in g["faqs"]]
    check("/api/faqs carries the credit", any(f.get("credit") == "Reviewed by the Test Maritime Museum." for f in faqs))
    r = client.post("/ask", json={"question_text": rec["title"], "faq_id": new_id, "museum_id": str(mid)}, headers=test)
    check("/ask returns the credit with the answer", r.json().get("credit") == "Reviewed by the Test Maritime Museum.",
          json.dumps(r.json())[:200])

    # ── Museum scope filters other museums' records (Irving, 11 Dec 2026) ──
    cod = next(e for e in m.FAQ_ALL if str(e.get("museum_id") or "") and str(e.get("museum_id")) != str(mid)
               and str(e.get("chunk_id", "")).startswith("faq_"))
    owner = str(cod["museum_id"])
    museum_of = {e.get("chunk_id"): str(e.get("museum_id") or "") for e in m.FAQ_ALL}

    def answered(q, museum=""):
        body = {"question_text": q, **({"museum_id": museum} if museum else {})}
        d = client.post("/ask", json=body, headers=test).json()
        return d.get("faq_id") or ((d.get("citations") or [{}])[0].get("chunk_id")) or ""

    check("without a museum, another museum's record still answers its own title", answered(cod["title"]) == cod["chunk_id"])
    check("on that museum's page it answers too", answered(cod["title"], owner) == cod["chunk_id"])
    got = answered(cod["title"], str(mid))
    check("on a different museum's page it never answers", museum_of.get(got, "") in ("", str(mid)), f"{got} (museum {museum_of.get(got)})")
    general = next(e for e in m.FAQ_ALL if str(e.get("chunk_id", "")).startswith("faq_") and not e.get("museum_id")
                   and answered(e["title"]) == e["chunk_id"])
    check("a record with no museum still answers on a museum page", answered(general["title"], str(mid)) == general["chunk_id"])

    # ── Part 4: the monthly report ──
    import datetime
    month = datetime.date.today().strftime("%Y-%m")
    with open(m.ASK_LOG_PATH, "a") as fh:
        for q, fid, museum in (("How long is she?", new_id, str(mid)), ("how long is she?", new_id, str(mid)),
                               ("Why is she orange?", "refusal", str(mid)), ("WHY is she orange?", "fallback", str(mid)),
                               ("Was she fast?", None, str(mid)), ("orange", "short_query", str(mid)),
                               ("Periscope colour?", new_id, ""), ("Unrelated", "faq_1", "")):
            fh.write(json.dumps({"q": q, "faq_id": fid, "museum_id": museum, "date": f"{month}-01", "via": "typed"}) + "\n")
    rep = m._museum_report(stored(), month)
    check("report counts the page's questions",
          rep["on_page"] == {"total": 6, "faq": 2, "fallback_source": 1, "not_answered": 2, "short": 1}, str(rep["on_page"]))
    check("report counts the boat's questions asked elsewhere", rep["elsewhere"] == 1, str(rep["elsewhere"]))
    check("report groups the top questions by entry", rep["top"] and rep["top"][0]["count"] == 2)
    check("report deduplicates gaps ignoring case", len(rep["gaps"]) == 1 and rep["gaps"][0]["count"] == 2, str(rep["gaps"]))
    check("report labels clicks by button", rep["clicks"] == [{"key": "tickets", "label": "Buy tickets", "count": 1}],
          str(rep["clicks"]))
    r = client.get(f"/admin/museums/{mid}/report?month={month}", headers=auth)
    check("report page renders", r.status_code == 200 and "Questions asked on your boat's page" in r.text
          and "exclude the site's own test traffic" in r.text)
    check("report page has no em dash", "\u2014" not in r.text)
    r = client.get(f"/admin/museums/{mid}/report?month={month}&format=csv", headers=auth)
    rows = list(csv.reader(io.StringIO(r.text)))
    check("report CSV downloads", r.status_code == 200 and rows[0] == ["section", "item", "count"] and len(rows) > 5)
    r = client.get(f"/admin/museums/{mid}/report?month=2001-01", headers=auth)
    check("an empty month says so, with no tables", "Nothing was recorded" in r.text and "<table" not in r.text)
    r = client.get(f"/admin/museums/{mid}/report?month=2026-13", headers=auth)
    check("a bad month is refused", r.status_code == 400)
    r = client.get(f"/admin/museums/{mid}/report")
    check("the report needs admin credentials", r.status_code in (401, 403), f"got {r.status_code}")

    # ── Museum export (11 Dec 2026) ──
    import zipfile
    seed_faqs = [e for e in m.FAQ_ALL if str(e.get("museum_id") or "") == str(oid)]
    seed_pages = [p for p in m._load_museum_pages() if str(p.get("museum_id") or "") == str(oid)]
    seed_videos = [v for v in m._load_videos_raw() if str(v.get("museum_id") or "") == str(oid)]
    r = client.get(f"/admin/museums/{oid}/export", headers=auth)
    check("export downloads a zip", r.status_code == 200 and r.headers.get("content-type") == "application/zip",
          f"{r.status_code} {r.headers.get('content-type')}")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    check("export holds the six parts", {"museum.json", "pages.json", "faqs.json", "videos.json", "index.html",
                                         "README.txt"} <= names, str(sorted(names))[:300])
    faqs_out = json.loads(z.read("faqs.json"))
    check("export carries every one of the museum's entries", len(faqs_out) == len(seed_faqs) and len(seed_faqs) > 0,
          f"{len(faqs_out)} of {len(seed_faqs)}")
    check("export marks each entry accepted or draft", all(f["status"] in ("accepted", "draft") for f in faqs_out))
    check("export leaves out who accepted", not any("accepted_by" in f for f in faqs_out))
    check("export carries the museum's pages", len(json.loads(z.read("pages.json"))) == len(seed_pages))
    vids = json.loads(z.read("videos.json"))
    check("export carries the museum's videos without rights or curator notes",
          len(vids) == len(seed_videos) and not any("rights_note" in v or "curator_note" in v for v in vids))
    other_row = json.loads(z.read("museum.json"))
    check("export carries the museum's record", int(other_row["id"]) == oid)
    readme = z.read("README.txt").decode()
    check("README says photographs and third-party video are not covered by CC BY 4.0",
          "Photographs and third-party video keep their own rights and are not covered by\nCC BY 4.0." in readme, readme[-400:])
    if other_row.get("header_image_url"):
        rel = other_row["header_image_url"].lstrip("/")
        check("export includes the header photograph", f"uploads/{rel}" in names, rel)
        check("index.html points at the photograph in the zip", f'src="uploads/{rel}"' in z.read("index.html").decode())
    import html as html_lib
    index = z.read("index.html").decode()
    check("index.html lists every entry", all(html_lib.escape(f["title"]) in index for f in faqs_out))
    check("nothing from another museum", not any(str(f.get("museum_id")) != str(oid) for f in faqs_out))
    r = client.get(f"/admin/museums/{oid}/export")
    check("export needs admin credentials", r.status_code in (401, 403), f"got {r.status_code}")
    r = client.get("/admin/museums/9999/export", headers=auth)
    check("export of an unknown museum is a 404", r.status_code == 404)

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
