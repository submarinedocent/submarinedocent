#!/usr/bin/env python3
"""Separate logins: named accounts with hashed passwords, and who did what.

Irving, 16 December 2026, after 30 records were deleted and the shared login
could not say by whom.

    python3 _test/test_admin_accounts.py

Runs against a temporary copy of the real corpora with made-up accounts.
"""
import base64
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "api"))
import admin_accounts as aa  # noqa: E402

failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + str(detail)) if not ok else ''}")
    if not ok:
        failures.append(label)


# Test-only passwords, made up here; 100,000 rounds keeps the run quick.
PASSWORDS = {"irving": "irving-test-pw-1", "dwight": "dwight-test-pw-2", "tools": "tools-test-pw-3"}
SHARED = ("shared-user", "shared-test-pw-0")


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def main():
    # The hash and the script.
    h = aa.hash_password("correct horse", iterations=aa.MIN_ITERATIONS)
    check("a hash verifies its own password only",
          aa.verify_password("correct horse", h) and not aa.verify_password("correct hors", h))
    check("the hash does not contain the password", "correct horse" not in h)
    accounts, warnings = aa.parse_accounts('{"irving": "plain-text-password"}')
    check("a plain-text password in ADMIN_ACCOUNTS is refused, and the warning does not quote it",
          accounts == {} and warnings and "plain-text-password" not in " ".join(warnings), warnings)
    accounts, warnings = aa.parse_accounts('{"irving": ')
    check("broken JSON is reported, not fatal, and not quoted", accounts == {} and warnings
          and '{"irving"' not in " ".join(warnings), warnings)

    import importlib.util
    spec = importlib.util.spec_from_file_location("hashpw", os.path.join(REPO, "scripts", "hash_admin_password.py"))
    hp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hp)
    secret = "a-long-test-password-9"
    hp.getpass.getpass = lambda prompt="": secret
    sys.argv = ["hash_admin_password.py", "Dwight"]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = hp.main()
    name, value = out.getvalue().strip().split(": ", 1)
    check("the hash script prints one line, name and hash, never the password",
          code == 0 and secret not in out.getvalue() and json.loads(name) == "dwight"
          and aa.verify_password(secret, json.loads(value)), out.getvalue())

    # The app, with three accounts and the old shared pair (the transition).
    root = tempfile.mkdtemp(prefix="accounts-")
    corpora = os.path.join(root, "corpora")
    shutil.copytree(os.path.join(REPO, "corpora"), corpora)
    os.environ["ADMIN_ACCOUNTS"] = json.dumps(
        {n: aa.hash_password(p, iterations=aa.MIN_ITERATIONS) for n, p in PASSWORDS.items()})
    os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"] = SHARED
    os.environ["ASKLOG_KEY"] = "asklog-test-key"
    os.environ["ANSWER_REVIEW_KEY"] = "review-test-key"
    m = load_app(copy=corpora)
    from fastapi.testclient import TestClient
    client = TestClient(m.app)
    auth = {n: basic(n, p) for n, p in PASSWORDS.items()}

    for n in PASSWORDS:
        r = client.get("/admin/faqs", headers=auth[n])
        check(f"{n} signs in", r.status_code == 200, r.status_code)
    check("the name is not case-sensitive (Dwight, dwight)",
          client.get("/admin/faqs", headers=basic("Dwight", PASSWORDS["dwight"])).status_code == 200)
    check("a wrong password is refused",
          client.get("/admin/faqs", headers=basic("dwight", PASSWORDS["irving"])).status_code == 401)
    check("an unknown name is refused",
          client.get("/admin/faqs", headers=basic("someone", PASSWORDS["irving"])).status_code == 401)
    check("the shared pair still works during the transition",
          client.get("/admin/faqs", headers=basic(*SHARED)).status_code == 200)

    # Everything Dwight does: every editor page, and every admin read the
    # shared login can make, answers him the same way.
    pages = sorted(f"/web/{f}" for f in os.listdir(os.path.join(REPO, "web"))
                   if f.endswith(".html") and m._is_admin_path(f"/web/{f}"))
    bad = [p for p in pages if client.get(p, headers=auth["dwight"]).status_code != 200]
    check(f"Dwight's account opens every editor page ({len(pages)})", not bad and len(pages) > 10, bad)
    reads = sorted({route.path for route in m.app.routes if "GET" in getattr(route, "methods", set())
                    and "{" not in route.path and "tts" not in route.path and "backup" not in route.path
                    and (m._is_admin_path(route.path) or m._is_museum_admin_path(route.path))})
    differ = [(p, a, b) for p in reads
              for a, b in [(client.get(p, headers=auth["dwight"]).status_code,
                            client.get(p, headers=basic(*SHARED)).status_code)] if a != b or a in (401, 403)]
    check(f"every admin read ({len(reads)}) answers Dwight as it answers the shared login", not differ, differ)
    r = client.get("/admin/backup", headers=auth["tools"])
    check("the tools account downloads the backup, as the 3:30 job does",
          r.status_code == 200 and r.content[:2] == b"\x1f\x8b", r.status_code)

    # Who did what.
    log_path = m._admin_log_path()
    target = next(e for e in m.FAQ_ALL if e["chunk_id"].startswith("faq_") and not e.get("draft"))
    cid = target["chunk_id"]
    r = client.put(f"/admin/faq/{cid}", json={"text": target["text"] + "<p>Edited by the test.</p>"},
                   headers=auth["dwight"])
    rec = next(e for e in m.FAQ_ALL if e["chunk_id"] == cid)
    check("a FAQ save records who made it and when", r.status_code == 200 and rec.get("updated_by") == "dwight"
          and rec.get("updated_at", "").endswith("Z"), {k: rec.get(k) for k in ("updated_by", "updated_at")})
    with open(log_path) as fh:
        last = json.loads(fh.readlines()[-1])
    check("the log line names the account, the record and the changed fields, not their values",
          last.get("account") == "dwight" and last.get("record") == cid and last.get("fields") == ["text"]
          and "Edited by the test" not in json.dumps(last), last)
    stamp = dict(rec)
    client.put(f"/admin/faq/{cid}", json={"text": rec["text"]}, headers=auth["irving"])
    rec = next(e for e in m.FAQ_ALL if e["chunk_id"] == cid)
    check("a save that changes nothing does not take over 'last changed by'",
          rec.get("updated_by") == "dwight" and rec.get("updated_at") == stamp.get("updated_at"))
    row = next(x for x in client.get("/admin/faqs", headers=auth["irving"]).json() if x["chunk_id"] == cid)
    check("the editor list carries who last changed each record", row.get("updated_by") == "dwight", row)

    before = json.loads(json.dumps(rec))
    client.delete(f"/admin/faq/{cid}", headers=auth["dwight"])
    trash = client.get("/admin/faq-trash", headers=auth["irving"]).json()
    check("the trash says who deleted a record",
          next((t for t in trash if t["chunk_id"] == cid), {}).get("deleted_by") == "dwight")
    client.post(f"/admin/faq-trash/{cid}/restore", headers=auth["irving"])
    rec = next((e for e in m.FAQ_ALL if e["chunk_id"] == cid), None)
    check("restore still gives the record back exactly as it was", rec == before)

    r = client.post("/admin/faq", json={"title": "Accounts test record", "text": "<p>Test only.</p>"},
                    headers=basic(*SHARED))
    new = next(e for e in m.FAQ_ALL if e["chunk_id"] == r.json().get("chunk_id"))
    check("a record made with the shared pair says 'shared'", new.get("updated_by") == "shared")

    # Every admin write route leaves a log line, whatever its answer.
    skip = ("tts", "youtube")  # these call outside services
    routes = sorted({(meth, route.path) for route in m.app.routes for meth in getattr(route, "methods", set())
                     if meth in ("POST", "PUT", "PATCH", "DELETE")
                     and (m._is_admin_path(route.path) or m._is_museum_admin_path(route.path))
                     and not any(s in route.path for s in skip)})
    missed, refused = [], []
    for meth, path in routes:
        url = path.replace("{", "").replace("}", "") + "-x"
        n0 = sum(1 for _ in open(log_path))
        r = client.request(meth, url, headers=auth["dwight"], json={})
        if sum(1 for _ in open(log_path)) != n0 + 1:
            missed.append(f"{meth} {path}")
        if r.status_code in (401, 403):
            refused.append(f"{meth} {path}")
    check(f"every admin write route ({len(routes)}) leaves a log line", not missed and len(routes) > 30, missed)
    check("and none of them refuses Dwight's login", not refused, refused)

    with open(log_path, encoding="utf-8") as fh:
        raw = fh.read()
    leaked = [n for n, p in list(PASSWORDS.items()) + [SHARED] if p in raw]
    check("the log never holds a password or an Authorization header",
          not leaked and "authorization" not in raw.lower() and "Basic " not in raw, leaked)
    r = client.get("/admin/admin-log", params={"account": "dwight"}, headers=auth["irving"]).json()
    check("Recent changes filters by person, newest first",
          r["entries"] and all(e["account"] == "dwight" for e in r["entries"])
          and r["entries"][0]["at"] >= r["entries"][-1]["at"] and "dwight" in r["accounts"])

    # The public site never shows who changed what.
    public = json.dumps(client.get("/api/faqs").json())
    ask = client.post("/ask", json={"question_text": target["title"], "compartment_id": "", "playhead_time_ms": 0},
                      headers={"X-SubDocent-Test": "1"}).text
    check("no public answer or FAQ list carries updated_by or an account name",
          "updated_by" not in public + ask and '"dwight"' not in public + ask)

    # The 3:32 review reads with its own keys, not the admin login.
    r = client.get("/asklog/recent", headers={"X-Asklog-Key": "asklog-test-key"})
    check("the question log opens with its key alone", r.status_code == 200, r.status_code)
    r = client.post("/answer-review/items", headers={"X-Review-Key": "review-test-key"}, json={"items": []})
    check("the answer review intake takes its key alone (not 401)", r.status_code not in (401, 403, 503),
          r.status_code)

    # Retiring the shared pair: it stops working, the accounts do not.
    m.ADMIN_USERNAME, m.ADMIN_PASSWORD = "", ""
    check("with the shared pair removed it is refused",
          client.get("/admin/faqs", headers=basic(*SHARED)).status_code == 401)
    check("and every named account still signs in",
          all(client.get("/admin/faqs", headers=auth[n]).status_code == 200 for n in PASSWORDS))
    saved = m.ADMIN_ACCOUNTS
    m.ADMIN_ACCOUNTS = aa.AccountChecker({})
    r = client.get("/admin/faqs", headers=auth["irving"])
    check("with no login configured at all, admin is off (503), as before", r.status_code == 503, r.status_code)
    m.ADMIN_ACCOUNTS = saved

    import importlib.util as iu
    spec = iu.spec_from_file_location("refresh_seed", os.path.join(REPO, "scripts", "refresh_seed.py"))
    rs = iu.module_from_spec(spec)
    spec.loader.exec_module(rs)
    out, _ = rs.transform("dieselsubs_faq_corpus.jsonl",
                          [{"chunk_id": "faq_1", "updated_by": "dwight", "updated_at": "2026-12-16T00:00:00Z"}])
    check("the public seed keeps no account names", out == [{"chunk_id": "faq_1"}]
          and "admin_log.jsonl" in rs.NEVER_SEED, out)

    shutil.rmtree(root, ignore_errors=True)
    print(f"\n  {'OK' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
