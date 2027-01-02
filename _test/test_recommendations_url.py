#!/usr/bin/env python3
"""/recommendations: the handout card's address reaches the Recommendations category.

The card's QR code and printed text give https://submarinedocent.org/recommendations
(Irving, 1 January 2027), and the card will not be reprinted.  This test holds:

  - the target names a category that exists, by its exact title, so renaming
    the category fails here instead of silently emptying the card's page;
  - /recommendations, with or without a trailing slash and in any
    capitalisation, answers with one 302 to that target, under any host;
  - nothing else changes: neighbouring paths still 404, museum short URLs
    still work;
  - "recommendations" is reserved, so no museum can take it as a slug.

    python3 _test/test_recommendations_url.py
"""
import json
import os
import shutil
import sys
import tempfile
import urllib.parse

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def category_titles(path):
    with open(path, encoding="utf-8") as fh:
        return {json.loads(line).get("title") for line in fh if line.strip()}


def target_category(target):
    parts = urllib.parse.urlsplit(target)
    return parts.path, urllib.parse.parse_qs(parts.query).get("cat", [None])[0]


def main():
    os.environ["ADMIN_USERNAME"] = "rec-test-admin"
    os.environ["ADMIN_PASSWORD"] = "rec-test-password"
    root = tempfile.mkdtemp(prefix="recurl-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    sys.path.insert(0, REPO)
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient
    client = TestClient(m.app)
    auth = ("rec-test-admin", "rec-test-password")

    print("  the target names a real category")
    path, cat = target_category(m.RECOMMENDATIONS_TARGET)
    check("target is the FAQ page", path == "/web/faqs.html", path)
    seed_titles = category_titles(os.path.join(REPO, "corpora", "dieselsubs_faq_categories.jsonl"))
    check(f"category {cat!r} exists in the seed, exact title", cat in seed_titles,
          f"seed titles: {sorted(t for t in seed_titles if t)}")
    api_titles = {c.get("title") for c in client.get("/api/faq-categories").json()}
    check(f"category {cat!r} is listed by /api/faq-categories", cat in api_titles)
    # Control: the same check on a renamed category reports it missing.
    renamed = os.path.join(root, "renamed.jsonl")
    with open(os.path.join(REPO, "corpora", "dieselsubs_faq_categories.jsonl"), encoding="utf-8") as src, \
            open(renamed, "w", encoding="utf-8") as dst:
        for line in src:
            row = json.loads(line)
            if row.get("title") == cat:
                row["title"] = cat + " (renamed)"
            dst.write(json.dumps(row, ensure_ascii=False) + "\n")
    check("control: a renamed category is caught", cat not in category_titles(renamed))

    print("  one 302, every spelling, every host")
    for p in ["/recommendations", "/recommendations/", "/Recommendations", "/RECOMMENDATIONS/",
              "/ReCommendations", "/recommendations?utm_source=card"]:
        for host in ["submarinedocent.org", "www.submarinedocent.org", "cobia.submarinedocent.org",
                     "submarinedocent-staging.onrender.com"]:
            r = client.get(p, headers={"host": host}, follow_redirects=False)
            check(f"GET {p} (Host {host}): 302 to the category",
                  r.status_code == 302 and r.headers.get("location") == m.RECOMMENDATIONS_TARGET,
                  f"{r.status_code} {r.headers.get('location')}")
    r = client.head("/recommendations", follow_redirects=False)
    check("HEAD /recommendations: 302", r.status_code == 302 and r.headers.get("location") == m.RECOMMENDATIONS_TARGET,
          f"{r.status_code}")
    r = client.get("/recommendations")
    check("following it lands on the FAQ page, 200, in one hop",
          r.status_code == 200 and len(r.history) == 1 and str(r.url).endswith(m.RECOMMENDATIONS_TARGET),
          f"{r.status_code} hops={len(r.history)} url={r.url}")
    r = client.post("/recommendations", follow_redirects=False)
    check("POST /recommendations is not redirected", r.status_code != 302, f"{r.status_code}")

    print("  nothing else changes")
    for p in ["/recommendationsx", "/recommendations/x", "/recommendation"]:
        r = client.get(p, follow_redirects=False)
        check(f"GET {p}: 404", r.status_code == 404, f"{r.status_code} {r.headers.get('location')}")
    museum = next(x for x in m._load_museums() if x.get("slug"))
    r = client.get(f"/{museum['slug']}", follow_redirects=False)
    check(f"control: museum short URL /{museum['slug']} still redirects to its page",
          r.status_code in (302, 307) and f"museum={museum['id']}" in (r.headers.get("location") or ""),
          f"{r.status_code} {r.headers.get('location')}")

    print("  reserved as a museum slug")
    check("reserved list holds it", "recommendations" in m.RESERVED_MUSEUM_SLUGS)
    for slug in ["recommendations", "Recommendations"]:
        r = client.post("/admin/museums", json={"name": "Reserved Slug Test", "slug": slug}, auth=auth)
        check(f"new museum with slug {slug!r}: refused 409 as reserved",
              r.status_code == 409 and "reserved" in r.text, f"{r.status_code} {r.text[:120]}")
    r = client.put(f"/admin/museums/{museum['id']}", json={**museum, "slug": "recommendations"}, auth=auth)
    check("existing museum renamed to 'recommendations': refused 409 as reserved",
          r.status_code == 409 and "reserved" in r.text, f"{r.status_code} {r.text[:120]}")
    check("that museum keeps its slug", m._museum_by_slug(museum["slug"]) is not None)
    r = client.post("/admin/museums", json={"name": "Reserved Slug Control", "slug": "rec-test-ok"}, auth=auth)
    check("control: an ordinary new slug is accepted", r.status_code == 200, f"{r.status_code} {r.text[:120]}")

    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
