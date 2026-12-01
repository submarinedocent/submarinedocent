#!/usr/bin/env python3
"""The shared site nav: Home, Ask the Docent, About, Get Involved, on every
page that uses the shared header, and every link served.

Ask the Docent joined the nav on 30 November 2026, and the Ask the Docent page
moved to the shared header then, keeping its own title bar (hero: false).

    python3 _test/test_site_nav.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


def read(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


def main():
    header = read("web/site-header.js")
    nav = re.search(r'<nav id="topnav">(.*?)</nav>', header, re.S).group(1)
    consts = dict(re.findall(r"const (\w+)\s*=\s*'([^']*)'", header))
    shown = re.sub(r"\$\{(\w+)\}", lambda mo: consts.get(mo.group(1), mo.group(0)), nav)
    names = [n.strip() for n in re.findall(r">([^<>]+)</a>", shown)]
    check("nav reads Home, Ask the Docent, About, Get Involved", names == ["Home", "Ask the Docent", "About", "Get Involved"], names)
    hrefs = {k: v for k, v in re.findall(r"const (\w+_HREF)\s*=\s*'([^']+)'", header)}
    used = re.findall(r'href="\$\{(\w+)\}"', nav)
    targets = [hrefs[u] for u in used]
    check("Ask the Docent links its page", hrefs.get("ASK_HREF") == "/web/askthedocent.html", hrefs)

    pages = [p for p in subprocess.run(["git", "ls-files", "web/*.html"], cwd=REPO, capture_output=True,
                                       text=True).stdout.split() if "SiteHeader.render" in read(p)]
    check("the Ask the Docent page uses the shared header", "web/askthedocent.html" in pages, pages)
    for p in pages:
        s = read(p)
        check(f"{p} loads site-header.js", "/web/site-header.js" in s)
        check(f"{p} has no banner of its own", '<div class="site-warning"' not in s)
    ask = read("web/askthedocent.html")
    check("the Ask page keeps its own title bar, without the shared title block",
          "SiteHeader.render({ hero: false })" in ask and "<h1>Ask the Docent</h1>" in ask)

    root = tempfile.mkdtemp(prefix="sitenav-")
    shutil.copytree(os.path.join(REPO, "corpora"), os.path.join(root, "corpora"))
    sys.path.insert(0, REPO)
    m = load_app(copy=os.path.join(root, "corpora"))
    from fastapi.testclient import TestClient
    client = TestClient(m.app)
    for t in targets:
        check(f"nav link {t} is served", client.get(t).status_code == 200)
    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
