#!/usr/bin/env python3
"""/healthz answers "ok" at once, with no login and no outside call.

Render's health check reads it (Irving, 27 December 2026).  Render waits 5
seconds; /health can wait 8 on a hung Groq.  This test holds /healthz to:

  - 200 with the body "ok" and Cache-Control: no-store, under every Host
    Render or a visitor might send, with no redirect;
  - no login, even with admin credentials configured;
  - no network connection of any kind, even with a Groq key set and its
    cached answer stale, which is exactly when /health goes to Groq;
  - an answer in well under a second while every outside connection hangs.

    python3 _test/test_healthz.py
"""
import os
import socket
import sys
import time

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

    print(f"\n{'FAILED' if failures else 'ok'}: {len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
