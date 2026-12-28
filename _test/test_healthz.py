#!/usr/bin/env python3
"""/healthz answers "ok" at once, with no login and no outside call.

Render's health check reads it (Irving, 27 December 2026).  Render waits 5
seconds; /health can wait 8 on a hung Groq.  This test holds /healthz to:

  - 200 with the body "ok" and Cache-Control: no-store, under every Host
    Render or a visitor might send, with no redirect;
  - no login, even with admin credentials configured;
  - no network connection of any kind, even with a Groq key set and its
    cached answer stale, which is exactly when /health goes to Groq;
  - an answer in well under a second while every outside connection hangs;
  - no access-log line when it succeeds, under a real uvicorn, while a failing
    answer, every other path, and the visitor routes still log (Irving, 28
    December 2026: Render calls it about every 5 seconds);
  - no file opened for writing, so it never reaches ask_log.jsonl or anything
    else on /data.  The site keeps no other visitor count.

    python3 _test/test_healthz.py
"""
import builtins
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from seed_guard import load_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

failures = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{('  ' + detail) if not ok else ''}")
    if not ok:
        failures.append(label)


def main():
    # Admin protection on, so "no login" is tested against a site that has one.
    os.environ["ADMIN_USERNAME"] = "healthz-test-admin"
    os.environ["ADMIN_PASSWORD"] = "healthz-test-password"
    os.environ.pop("GROQ_API_KEY", None)
    sys.path.insert(0, REPO)
    m = load_app()
    from fastapi.testclient import TestClient

    client = TestClient(m.app)

    print("  answer, hosts, redirects")
    hosts = ["", "submarinedocent.org", "subdocentai-demo.onrender.com",
             "submarinedocent-staging.onrender.com", "10.0.0.7:10000", "127.0.0.1:10000",
             "localhost", "cobia.submarinedocent.org", "staging.submarinedocent.org"]
    for host in hosts:
        r = client.get("/healthz", headers={"host": host} if host else {}, follow_redirects=False)
        check(f"Host {host or '(none)'}: 200 \"ok\"", r.status_code == 200 and r.text == "ok",
              f"{r.status_code} {r.text[:60]!r} location={r.headers.get('location')}")
    r = client.get("/healthz")
    check("Cache-Control: no-store", r.headers.get("cache-control") == "no-store", r.headers.get("cache-control", ""))

    print("  no login")
    r = client.get("/healthz")
    check("no Authorization header: 200, no challenge",
          r.status_code == 200 and "www-authenticate" not in r.headers, f"{r.status_code}")
    r = client.get("/admin/faqs")
    check("control: an admin path still asks for a login", r.status_code == 401, f"{r.status_code}")

    print("  no outside call")
    attempts = []
    real_connect = socket.socket.connect
    real_create = socket.create_connection
    real_getaddrinfo = socket.getaddrinfo

    def hang(*args, **kwargs):
        attempts.append(args[1:2] or args[:1])
        time.sleep(3)
        raise OSError("outside connection blocked by test_healthz")

    socket.socket.connect = lambda self, *a, **k: hang(self, *a)
    socket.create_connection = lambda *a, **k: hang(None, *a)
    socket.getaddrinfo = lambda *a, **k: hang(None, *a)
    # A Groq key with a stale cached answer: the state in which /health calls out.
    m._GROQ_API_KEY = "healthz-test-not-a-key"
    try:
        with m._groq_lock:
            m._groq_checked_at = 0.0
        t = time.perf_counter()
        r = client.get("/healthz")
        took = time.perf_counter() - t
        check("200 \"ok\" with the Groq answer stale", r.status_code == 200 and r.text == "ok")
        check("no connection attempted", attempts == [], f"{len(attempts)} attempt(s): {attempts[:3]}")
        check("answered in under 0.5 s while outside connections hang", took < 0.5, f"{took:.2f} s")

        # Control: the guard catches a real outside call, so the line above means something.
        client.get("/health")
        check("control: /health in the same state does try to connect", len(attempts) > 0,
              "guard saw nothing; the no-connection check proves nothing")
    finally:
        socket.socket.connect = real_connect
        socket.create_connection = real_create
        socket.getaddrinfo = real_getaddrinfo
        m._GROQ_API_KEY = ""

    print("  no file written: ask_log.jsonl and the rest of /data")
    tmp = tempfile.mkdtemp(prefix="healthz-asklog-")
    real_ask_log = m.ASK_LOG_PATH
    m.ASK_LOG_PATH = os.path.join(tmp, "ask_log.jsonl")
    writes = []
    real_open = builtins.open

    def watching_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            writes.append((str(file), mode))
        return real_open(file, mode, *a, **k)

    builtins.open = watching_open
    try:
        for _ in range(5):
            client.get("/healthz")
        check("five /healthz calls open no file for writing", writes == [], f"{writes[:3]}")
        check("ask_log.jsonl not created", not os.path.exists(m.ASK_LOG_PATH))
        # Control: a visitor question does write the log, so the watch above works.
        r = client.post("/ask", json={"question_text": "How deep could a fleet boat dive?"})
        logged = os.path.exists(m.ASK_LOG_PATH) and os.path.getsize(m.ASK_LOG_PATH) > 0
        check("control: a visitor question writes ask_log.jsonl and the watch sees it",
              r.status_code == 200 and logged and any(f == m.ASK_LOG_PATH for f, _ in writes),
              f"status {r.status_code}, logged={logged}, writes={writes[:3]}")
    finally:
        builtins.open = real_open
        m.ASK_LOG_PATH = real_ask_log

    print("  access log: the filter on its own")
    quiet = [f for f in logging.getLogger("uvicorn.access").filters
             if type(f).__name__ == "_QuietHealthCheckLog"]
    check("one quiet filter on uvicorn.access", len(quiet) == 1, f"{len(quiet)} found")

    def kept(path, status):
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0,
                                '%s - "%s %s HTTP/%s" %d',
                                ("10.0.0.7:5555", "GET", path, "1.1", status), None)
        return all(f.filter(rec) for f in quiet)

    for path, status, want in [("/healthz", 200, False), ("/healthz?probe=1", 204, False),
                               ("/healthz", 404, True), ("/healthz", 405, True),
                               ("/healthz", 500, True), ("/healthz", 503, True),
                               ("/health", 200, True), ("/healthzz", 200, True),
                               ("/ask", 200, True), ("/", 200, True)]:
        check(f"{path} {status}: {'logged' if want else 'dropped'}", kept(path, status) == want)
    other = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, "/healthz 200", None, None)
    check("a line of any other shape is logged", all(f.filter(other) for f in quiet))

    print("  access log: a real uvicorn")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ, CONTENT_ROOT=os.path.join(REPO, "corpora"), RATE_LIMITS="off")
    env.pop("SAMPLE_CONTENT_MODE", None)
    log_path = os.path.join(tmp, "uvicorn.log")
    with real_open(log_path, "w") as log:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1",
                                 "--port", str(port)], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"

    def status_of(path, method="GET"):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, method=method), timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        for _ in range(100):
            try:
                if status_of("/healthz") == 200:
                    break
            except OSError:
                time.sleep(0.2)
        codes = [status_of("/healthz") for _ in range(5)] + [status_of("/healthz?probe=1")]
        head = status_of("/healthz", "HEAD")
        control = status_of("/health")
        missing = status_of("/no-such-page")
        time.sleep(0.5)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    text = real_open(log_path).read()
    lines = [l for l in text.splitlines() if '"GET ' in l or '"HEAD ' in l]
    check("uvicorn answered /healthz 200 six times", codes == [200] * 6, f"{codes}")
    check("none of those six appears in uvicorn's access log",
          not any('"GET /healthz' in l for l in lines),
          "\n".join(l for l in lines if "/healthz" in l)[:400])
    check(f"a failing /healthz (HEAD, {head}) is logged", head >= 400 and
          any('"HEAD /healthz' in l and str(head) in l for l in lines), f"{lines[-6:]}")
    check(f"control: /health ({control}) is logged", any('"GET /health ' in l for l in lines), f"{lines[-6:]}")
    check(f"control: a missing page ({missing}) is logged", any("/no-such-page" in l for l in lines), f"{lines[-6:]}")

    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
