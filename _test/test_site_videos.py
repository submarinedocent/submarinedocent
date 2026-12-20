#!/usr/bin/env python3
"""Videos about the site: one list of IDs, nothing loaded from YouTube before a
click, and none of them in the submarine video catalog (Irving, 20 Dec 2026).

    python3 _test/test_site_videos.py
"""
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


def read(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


listing = read("web/site-videos.js")
entries = dict(re.findall(r"^\s*(\w+):\s*\{ id: '([^']*)'", listing, re.M))
check("the four entries are listed", list(entries) == ["intro", "film", "behind", "underHood"], list(entries))
ids = [i for i in entries.values() if i]
check("every ID given looks like a YouTube ID", all(re.fullmatch(r"[A-Za-z0-9_-]{11}", i) for i in ids), ids)

# for-museums.html arrives with the museum offer; checked once it is here.
pages = [p for p in ("web/welcome.html", "web/about.html", "web/for-museums.html")
         if os.path.exists(os.path.join(REPO, p))]
for page in pages:
    html = read(page)
    check(f"{page} holds no player before a click", "<iframe" not in html and "youtube.com/iframe_api" not in html)
    check(f"{page} loads the list before the player",
          0 < html.find('src="/web/site-videos.js"') < html.find('src="/web/site-video-player.js"'))
    check(f"{page} names no ID from the list", not any(i in html for i in ids))
    used = set(re.findall(r'data-site-video="(\w+)"', html))
    check(f"{page} uses only listed videos", used <= set(entries), used)

player = read("web/site-video-player.js")
check("the player uses the nocookie host", "https://www.youtube-nocookie.com/embed/" in player
      and "www.youtube.com/embed" not in player)
for corpus in ("corpora/videos.jsonl", "corpora/dieselsubs_faq_corpus.jsonl"):
    text = read(corpus)
    check(f"{corpus} holds none of them", not any(i in text for i in ids))

print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
