from __future__ import annotations
import base64
import collections
from datetime import date as _date
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
import functools
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import shutil
import unicodedata
import urllib.parse
import uuid
import httpx
from typing import Dict, List, Tuple, Any, Optional

app = FastAPI(title="SubmarineDocent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local demo
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve web/ as static files at /
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, "web")


def _load_local_env_defaults() -> None:
    """Load .env defaults without overriding real environment variables.

    Local startup scripts usually export these first, but direct uvicorn runs
    may skip that step and unexpectedly disable admin auth and local corpus
    routing. This keeps local behavior consistent while preserving deployed env.
    """
    for filename in (".env.local", ".env"):
        path = os.path.join(BASE_DIR, filename)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    if not key:
                        continue
                    value = value.strip()
                    if ((value.startswith('"') and value.endswith('"'))
                            or (value.startswith("'") and value.endswith("'"))):
                        value = value[1:-1]
                    os.environ.setdefault(key, value)
        except OSError:
            # Keep startup resilient when local env files are unreadable.
            continue


_load_local_env_defaults()

# Render persistent disk.  Editable corpora live here so on-site edits survive a
# redeploy; see _editable_corpus_path below.  Pages that are deployed but not
# published to the repository live under <disk>/web for the same reason — a
# redeploy rebuilds the container from git, so anything absent from git and not
# on the disk is gone.
# SUBDOCENT_DATA_DIR exists for the redeploy test; production never sets it.
_RENDER_DATA_DIR = os.getenv("SUBDOCENT_DATA_DIR", "/data")
_UNPUBLISHED_WEB_DIR = os.path.join(_RENDER_DATA_DIR, "web")


def _unpublished_page_path(filename: str) -> Optional[str]:
    """Locate a page that ships outside the repository.

    Checks the persistent disk first, so a deployment serves the uploaded copy,
    then the ordinary checkout, so local development works for anyone who holds
    the file. Returns None when neither exists, letting the caller answer with
    an explanation instead of a stack trace.
    """
    # Callers pass a literal today, but keep this a lookup of one file in one
    # of two directories rather than something a path could ever escape.
    filename = os.path.basename(filename)
    if not filename:
        return None
    for candidate in (os.path.join(_UNPUBLISHED_WEB_DIR, filename),
                      os.path.join(WEB_DIR, filename)):
        if os.path.isfile(candidate):
            return candidate
    return None


def _env_flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _resolve_path_setting(raw_value: str, default_path: str) -> str:
    value = (raw_value or "").strip()
    if not value:
        return default_path
    if os.path.isabs(value):
        return value
    return os.path.abspath(os.path.join(BASE_DIR, value))


DEFAULT_CORPORA_DIR = os.path.join(BASE_DIR, "corpora")
SAMPLE_CORPORA_DIR = os.path.join(BASE_DIR, "sample_data", "corpora")
REQUIRED_CORPORA_FILES = (
    "dieselsubs_faq_corpus.jsonl",
    "dieselsubs_faq_categories.jsonl",
    "dieselsubs_shorts_corpus.jsonl",
    "dieselsubs_glossary.jsonl",
    "incidents.jsonl",
    "eternal_patrol.jsonl",
)


def _corpora_has_required_files(directory: str) -> bool:
    return all(os.path.exists(os.path.join(directory, filename)) for filename in REQUIRED_CORPORA_FILES)


def _determine_corpora_dir(
    requested_root: str,
    explicit_sample_mode: bool,
    default_dir: str,
    sample_dir: str,
) -> Tuple[str, bool, bool]:
    if requested_root:
        resolved_dir = _resolve_path_setting(requested_root, default_dir)
        return resolved_dir, os.path.abspath(resolved_dir) == os.path.abspath(sample_dir), False

    if explicit_sample_mode:
        return sample_dir, True, False

    if _corpora_has_required_files(default_dir):
        return default_dir, False, False

    if _corpora_has_required_files(sample_dir):
        print("⚠️ Default corpora missing; falling back to bundled sample corpus")
        return sample_dir, True, True

    return default_dir, False, False


REQUESTED_CONTENT_ROOT = os.getenv("CONTENT_ROOT", "").strip()
CORPORA_DIR, SAMPLE_CONTENT_MODE, AUTO_SAMPLE_FALLBACK = _determine_corpora_dir(
    REQUESTED_CONTENT_ROOT,
    _env_flag("SAMPLE_CONTENT_MODE"),
    DEFAULT_CORPORA_DIR,
    SAMPLE_CORPORA_DIR,
)


def _csv_env(name: str, default: str) -> Tuple[str, ...]:
    raw_value = os.getenv(name, default)
    return tuple(part.strip() for part in raw_value.split(",") if part.strip())


LEGACY_DOMAIN_HOSTS = set(_csv_env("LEGACY_DOMAIN_HOSTS", "submarinedocent.com,www.submarinedocent.com"))
LEGACY_DOMAIN_TARGET = os.getenv("LEGACY_DOMAIN_TARGET", "https://submarinedocent.org").strip()
DEFAULT_ROOT_REDIRECT = os.getenv("DEFAULT_ROOT_REDIRECT", "/web/welcome.html").strip() or "/web/welcome.html"
RETURNING_VISITOR_REDIRECT = os.getenv("RETURNING_VISITOR_REDIRECT", "/web/faqs.html").strip() or "/web/faqs.html"
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()
MUSEUM_ADMIN_USERNAME = os.getenv("MUSEUM_ADMIN_USERNAME", "").strip()
MUSEUM_ADMIN_PASSWORD = os.getenv("MUSEUM_ADMIN_PASSWORD", "").strip()
PREVIEW_USERNAME = os.getenv("PREVIEW_USERNAME", "").strip()
PREVIEW_PASSWORD = os.getenv("PREVIEW_PASSWORD", "").strip()
ADMIN_PAGE_PATHS = {
    "/feedback.html",
    "/web/feedback.html",
    "/review.html",
    "/web/review.html",
    "/faq_editor.html",
    "/web/faq_editor.html",
    "/edit.html",
    "/web/edit.html",
    # A debug page that calls /ask with any compartment and playhead; it was
    # public until 5 October 2026.
    "/test.html",
    "/web/test.html",
}
def _request_host(request: Request) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return host.split(",", 1)[0].strip().split(":", 1)[0].lower()


def _is_admin_path(path: str) -> bool:
    return (
        path.startswith("/admin/")
        or path == "/feedback/list"
        or path in ADMIN_PAGE_PATHS
        or (path.startswith("/web/edit_") and path.endswith(".html"))
    )


def _is_museum_admin_path(path: str) -> bool:
    return (
        path.startswith("/admin/museum_pages")
        or path == "/web/edit_museum_pages.html"
        or path == "/edit_museum_pages.html"
    )


# ── Admin auth throttling ────────────────────────────────────────────────────
# Basic auth with no throttle is an open invitation to guess, and the source is
# public: an attacker knows the exact endpoints and the realm string. One
# authenticated GET of /admin/backup returns the whole /data disk, so the
# password is the only thing between a guesser and the entire dataset.
#
# Failures are counted, not requests. A request limiter would either throttle a
# curator doing ordinary work or, set loose enough not to, fail to stop guessing.
# The window is in-process: a single uvicorn worker needs no shared store, and a
# restart clearing the counters is acceptable for this threat -- an attacker
# cannot force a restart, and a deploy is not a bypass anyone can schedule.
ADMIN_AUTH_FAIL_LIMIT = int(os.getenv("ADMIN_AUTH_FAIL_LIMIT", "5"))
ADMIN_AUTH_FAIL_WINDOW = int(os.getenv("ADMIN_AUTH_FAIL_WINDOW_SECONDS", "900"))

_auth_failures: Dict[str, List[float]] = {}
_auth_failures_lock = threading.Lock()
# Backstop across every address at once.  Per-address limiting assumes the key
# cannot be chosen by the caller; if that assumption is ever wrong -- a new edge,
# a misconfigured header, a chain shape we did not anticipate -- this still caps
# the whole surface.  A working spoof buys ADMIN_AUTH_GLOBAL_LIMIT attempts in
# the window, not unlimited ones.
ADMIN_AUTH_GLOBAL_LIMIT = int(os.getenv("ADMIN_AUTH_GLOBAL_LIMIT", "50"))
_auth_failures_global: List[float] = []
# Cap the table so a spray across forged X-Forwarded-For values cannot grow it
# without bound. Well past any plausible number of real admin clients.
_AUTH_FAILURE_MAX_KEYS = 4096


# Which header the edge sets, and how many hops it adds, decide what the limiter
# may safely key on.
#
# In this deployment there is no CDN of our own: DNS is at Namecheap with an A
# record straight to Render, so exactly one trusted proxy (Render's) sits in
# front of the app and appends to X-Forwarded-For.  TRUSTED_PROXY_HOPS=1 is
# therefore the production setting, and CLIENT_IP_HEADER goes unused -- nothing
# sets CF-Connecting-IP here.  The header is still tried first so that putting a
# CDN in front later is a configuration change rather than a code change; an
# absent header simply falls through to the X-Forwarded-For path.
CLIENT_IP_HEADER = os.getenv("CLIENT_IP_HEADER", "cf-connecting-ip").strip().lower()
TRUSTED_PROXY_HOPS = max(1, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))


def _client_ip(request: Request) -> str:
    """The caller's address, as recorded by infrastructure we trust.

    NEVER the leftmost X-Forwarded-For entry.  Each proxy *appends* to that
    header, so the leftmost value is whatever the client itself sent: keying on
    it lets an attacker pick a fresh bucket per request by varying the header,
    and the per-address limit becomes unlimited guessing.  The cap on the table
    bounds memory, not attempts.

    Order of preference:
      1. CLIENT_IP_HEADER (default CF-Connecting-IP).  Cloudflare overwrites it
         on every request, so a client-supplied value cannot survive.
      2. The X-Forwarded-For entry TRUSTED_PROXY_HOPS from the right -- the one
         the nearest trusted proxy appended, not the one the client wrote.
         uvicorn's own ProxyHeadersMiddleware walks the list in reverse for the
         same reason.
      3. The connection peer, for a direct (unproxied) deployment.
    """
    trusted = request.headers.get(CLIENT_IP_HEADER, "").strip()
    if trusted:
        return trusted

    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            # hops[-1] is what the nearest proxy added; -2 the one before it.
            return hops[max(0, len(hops) - TRUSTED_PROXY_HOPS)]

    client = request.client
    return client.host if client else "unknown"


def _auth_retry_after(ip: str) -> Optional[int]:
    """Seconds until this caller may try again, or None if it may try now.

    Two gates: this address, and the whole surface.
    """
    now = time.time()
    with _auth_failures_lock:
        global _auth_failures_global
        _auth_failures_global = [t for t in _auth_failures_global
                                 if now - t < ADMIN_AUTH_FAIL_WINDOW]
        if len(_auth_failures_global) >= ADMIN_AUTH_GLOBAL_LIMIT:
            return max(1, int(ADMIN_AUTH_FAIL_WINDOW - (now - _auth_failures_global[0])))

        hits = [t for t in _auth_failures.get(ip, []) if now - t < ADMIN_AUTH_FAIL_WINDOW]
        if hits:
            _auth_failures[ip] = hits
        else:
            _auth_failures.pop(ip, None)
        if len(hits) < ADMIN_AUTH_FAIL_LIMIT:
            return None
        return max(1, int(ADMIN_AUTH_FAIL_WINDOW - (now - hits[0])))


def _record_auth_failure(ip: str) -> None:
    now = time.time()
    with _auth_failures_lock:
        if ip not in _auth_failures and len(_auth_failures) >= _AUTH_FAILURE_MAX_KEYS:
            # Drop whichever address has the oldest activity rather than refuse
            # to record, so the table cannot be used to disable the limiter.
            oldest = min(_auth_failures, key=lambda k: _auth_failures[k][-1])
            _auth_failures.pop(oldest, None)
        _auth_failures.setdefault(ip, []).append(now)
        _auth_failures_global.append(now)


def _clear_auth_failures(ip: str) -> None:
    """A correct password ends the streak, so a curator who mistypes is not
    locked out later by attempts they already recovered from."""
    # Deliberately does not touch the global tally: one curator signing in
    # correctly is not evidence that a spray from elsewhere has stopped.
    with _auth_failures_lock:
        _auth_failures.pop(ip, None)


def _too_many_attempts(realm: str, retry_after: int) -> PlainTextResponse:
    return PlainTextResponse(
        f"Too many failed sign-in attempts. Try again in {retry_after} seconds.",
        status_code=429,
        headers={"Retry-After": str(retry_after), "WWW-Authenticate": f'Basic realm="{realm}"'},
    )


def _check_basic_auth(request: Request, username: str, password: str) -> bool:
    header = request.headers.get("authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        raw_value = header.split(" ", 1)[1]
        decoded = base64.b64decode(raw_value).decode("utf-8")
        provided_user, provided_password = decoded.split(":", 1)
    except Exception:
        return False
    return secrets.compare_digest(provided_user, username) and secrets.compare_digest(provided_password, password)


def _basic_auth_challenge(realm: str, detail: str, status_code: int = 401) -> PlainTextResponse:
    return PlainTextResponse(
        detail,
        status_code=status_code,
        headers={"WWW-Authenticate": f'Basic realm="{realm}"'},
    )


# ── Visitor rate limits ─────────────────────────────────────────────────────
# Added 27 November 2026, before the film brought a traffic spike (Irving).
# Before this, /ask, /tts, /transcribe and the two visitor forms took any number
# of requests.  /ask costs only CPU; /tts and /transcribe cost money per call;
# the forms write to /data.
#
# Privacy: an address is a dictionary key in this process's memory and nothing
# else.  It is never printed, logged or written to disk, and a restart forgets
# every count.  Fixed windows (a start time and a count per limit) rather than a
# list of request times keep each address to a few numbers, so the table stays
# small however many visitors arrive; at _RATE_MAX_KEYS the address unseen for
# longest is dropped.  The global caps below bound spending even then.
#
# Every limit is an environment variable, so it can be tightened on Render
# without a code change.  RATE_LIMITS=off turns them all off.
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _rate_limits_on() -> bool:
    return os.getenv("RATE_LIMITS", "on").strip().lower() not in ("off", "0", "false", "no")


_RATE_MAX_KEYS = _env_int("RATE_LIMIT_MAX_KEYS", 50000)

# Per visitor, as (requests, window in seconds).
_VISITOR_LIMITS: Dict[str, List[Tuple[int, int]]] = {
    "ask": [(_env_int("ASK_LIMIT_PER_MINUTE", 20), 60), (_env_int("ASK_LIMIT_PER_HOUR", 200), 3600)],
    # Counted only when a new clip is generated; a cached clip costs nothing.
    "tts": [(_env_int("TTS_LIMIT_PER_HOUR", 60), 3600)],
    "transcribe": [(_env_int("TRANSCRIBE_LIMIT_PER_10_MIN", 20), 600),
                   (_env_int("TRANSCRIBE_LIMIT_PER_DAY", 100), 86400)],
    # Contact-form messages and historian questions, together.
    "message": [(_env_int("MESSAGE_LIMIT_PER_HOUR", 5), 3600)],
    # Thumbs up/down on an answer: one per answer, so looser than messages.
    "rating": [(_env_int("RATING_LIMIT_PER_HOUR", 60), 3600)],
}
# Site-wide caps on what costs money.
_GLOBAL_LIMITS: Dict[str, List[Tuple[int, int]]] = {
    "tts": [(_env_int("TTS_NEW_CLIPS_PER_DAY", 3000), 86400)],
    "transcribe": [(_env_int("TRANSCRIBE_PER_DAY", 5000), 86400)],
}

_rate_lock = threading.Lock()
_rate_table: "collections.OrderedDict[Tuple[str, str], List[List[float]]]" = collections.OrderedDict()


def _rate_take(bucket: str, key: str, limits: List[Tuple[int, int]]) -> Optional[int]:
    """Count one request for key, or return the seconds until it may try again.

    A refused request is not counted, so a caller who keeps trying is let back
    in when the window ends rather than held out by their own retries.
    """
    now = time.time()
    with _rate_lock:
        slot = _rate_table.get((bucket, key))
        if slot is None:
            slot = [[now, 0] for _ in limits]
            _rate_table[(bucket, key)] = slot
            while len(_rate_table) > _RATE_MAX_KEYS:
                _rate_table.popitem(last=False)
        else:
            _rate_table.move_to_end((bucket, key))
        for window, (count, seconds) in zip(slot, limits):
            if now - window[0] >= seconds:
                window[0], window[1] = now, 0
            if window[1] >= count:
                return max(1, math.ceil(seconds - (now - window[0])))
        for window in slot:
            window[1] += 1
    return None


def _rate_check(request: Request, bucket: str, detail: str, site_wide: bool = False) -> None:
    """Raise a 429 with Retry-After when this visitor, or the site, is over the limit."""
    if not _rate_limits_on():
        return
    retry = _rate_take(bucket, _client_ip(request), _VISITOR_LIMITS[bucket])
    if retry is None and site_wide and bucket in _GLOBAL_LIMITS:
        retry = _rate_take(bucket, "*", _GLOBAL_LIMITS[bucket])
    if retry is not None:
        raise HTTPException(status_code=429, detail=detail,
                            headers={"Retry-After": str(retry), "Cache-Control": "no-store"})


def _rate_reset() -> None:
    """Forget every count.  For tests."""
    with _rate_lock:
        _rate_table.clear()


# The page shows its own wording for each refusal (askthedocent.html); these
# details are for anyone calling the API directly.
RATE_DETAIL_ASK = "You're asking faster than the docent can answer. Please wait a minute, then try again."
RATE_DETAIL_TTS = "Spoken answers are paused for now. The written answer is above."
RATE_DETAIL_TRANSCRIBE = "Voice questions are paused for a moment. Type your question below."
RATE_DETAIL_MESSAGE = "Too many messages from this connection in the last hour. Please try again later."
RATE_DETAIL_RATING = "Too many ratings from this connection in the last hour."

# Largest request body each visitor endpoint accepts, checked from
# Content-Length before the body is read.  A voice recording stops at 30
# seconds on the page, which at the highest bitrate a browser uses is under
# 1 MB; /contact carries the same recording plus text.
TRANSCRIBE_MAX_AUDIO_BYTES = _env_int("TRANSCRIBE_MAX_AUDIO_BYTES", 2_000_000)
_BODY_LIMITS: Dict[str, int] = {
    "/ask": 16_384,
    "/tts": 16_384,
    "/feedback": 65_536,
    "/transcribe": TRANSCRIBE_MAX_AUDIO_BYTES + 100_000,
    "/contact": TRANSCRIBE_MAX_AUDIO_BYTES + 100_000,
}


@app.middleware("http")
async def redirect_legacy_domain(request: Request, call_next):
    host = _request_host(request)
    if host in LEGACY_DOMAIN_HOSTS:
        target = f"{LEGACY_DOMAIN_TARGET}{request.url.path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(url=target, status_code=308)
    return await call_next(request)


# A staging copy must not be indexed, or search engines list a second
# submarinedocent.org.  Any host with "staging" in its name gets the header with
# no configuration; SITE_NOINDEX=1 forces it on any other host.  A header rather
# than robots.txt: a Disallow stops crawlers reading the page, so they never see
# the noindex and can still list a linked URL.  Production is never matched by
# default, so a change to its hostname cannot de-list it.
SITE_NOINDEX = os.getenv("SITE_NOINDEX", "").strip().lower() in ("1", "true", "yes")


@app.middleware("http")
async def noindex_staging(request: Request, call_next):
    response = await call_next(request)
    if SITE_NOINDEX or "staging" in _request_host(request):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.middleware("http")
async def limit_visitor_body_size(request: Request, call_next):
    """Refuse an oversized visitor request before its body is read."""
    limit = _BODY_LIMITS.get(request.url.path)
    if limit and request.method == "POST":
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > limit:
            return JSONResponse({"detail": "This request is too large."}, status_code=413,
                                headers={"Cache-Control": "no-store"})
    return await call_next(request)


@app.middleware("http")
async def protect_sensitive_routes(request: Request, call_next):
    path = request.url.path
    needs_auth = _is_museum_admin_path(path) or _is_admin_path(path)
    # Admin stays on the main site.  On a museum's own hostname the admin pages
    # and API do not exist, so they answer 404 rather than ask for a password.
    if needs_auth and _museum_by_host(_request_host(request)) is not None:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    ip = _client_ip(request) if needs_auth else ""
    if needs_auth:
        retry_after = _auth_retry_after(ip)
        if retry_after is not None:
            realm = ("SubmarineDocent Museum Admin" if _is_museum_admin_path(path)
                     else "SubmarineDocent Admin")
            return _too_many_attempts(realm, retry_after)

    if _is_museum_admin_path(path):
        super_ok = (
            ADMIN_USERNAME and ADMIN_PASSWORD
            and _check_basic_auth(request, ADMIN_USERNAME, ADMIN_PASSWORD)
        )
        museum_ok = (
            MUSEUM_ADMIN_USERNAME and MUSEUM_ADMIN_PASSWORD
            and _check_basic_auth(request, MUSEUM_ADMIN_USERNAME, MUSEUM_ADMIN_PASSWORD)
        )
        if not super_ok and not museum_ok:
            if not (ADMIN_USERNAME and ADMIN_PASSWORD) and not (MUSEUM_ADMIN_USERNAME and MUSEUM_ADMIN_PASSWORD):
                return _basic_auth_challenge(
                    "SubmarineDocent Museum Admin",
                    "Museum admin access is disabled. Set MUSEUM_ADMIN_USERNAME and MUSEUM_ADMIN_PASSWORD to enable it.",
                    status_code=503,
                )
            # 503 above means no credentials are configured, which is not a
            # guess and must not count against the caller.
            _record_auth_failure(ip)
            return _basic_auth_challenge("SubmarineDocent Museum Admin", "Authentication required.")
        _clear_auth_failures(ip)
    elif _is_admin_path(path):
        if not ADMIN_USERNAME or not ADMIN_PASSWORD:
            return _basic_auth_challenge(
                "SubmarineDocent Admin",
                "Admin access is disabled. Set ADMIN_USERNAME and ADMIN_PASSWORD to enable it.",
                status_code=503,
            )
        if not _check_basic_auth(request, ADMIN_USERNAME, ADMIN_PASSWORD):
            _record_auth_failure(ip)
            return _basic_auth_challenge("SubmarineDocent Admin", "Authentication required.")
        _clear_auth_failures(ip)
    return await call_next(request)

@app.get("/", include_in_schema=False)
def root_redirect(request: Request):
    # A museum's own hostname serves its page at /, not a redirect, so the
    # address bar keeps the museum's address (Cobia showcase, part 3).
    museum = _museum_by_host(_request_host(request))
    if museum is not None:
        return _museum_host_page(museum)
    if request.cookies.get("visited") == "1":
        return RedirectResponse(url=RETURNING_VISITOR_REDIRECT)
    return RedirectResponse(url=DEFAULT_ROOT_REDIRECT)

if os.path.isdir(WEB_DIR):
    # Convenience redirect: /feedback.html → /web/feedback.html
    @app.get("/feedback.html", include_in_schema=False)
    def redirect_feedback_html():
        return RedirectResponse(url="/web/feedback.html")

    # Convenience redirect: /welcome.html → /web/welcome.html
    @app.get("/welcome.html", include_in_schema=False)
    def redirect_welcome_html(request: Request):
        target = "/web/welcome.html"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(url=target)

    # Convenience redirect: /review.html → /web/review.html
    @app.get("/review.html", include_in_schema=False)
    def redirect_review_html():
        return RedirectResponse(url="/web/review.html")

    # Convenience redirect: /faq_editor.html → /web/faq_editor.html
    @app.get("/faq_editor.html", include_in_schema=False)
    def redirect_faq_editor_html():
        return RedirectResponse(url="/web/faq_editor.html")

    # Convenience redirect: /edit_glossary.html → /web/edit_glossary.html
    @app.get("/edit_glossary.html", include_in_schema=False)
    def redirect_edit_glossary_html():
        return RedirectResponse(url="/web/edit_glossary.html")

    # Convenience redirect: /edit_incidents.html → /web/edit_incidents.html
    @app.get("/edit_incidents.html", include_in_schema=False)
    def redirect_edit_incidents_html():
        return RedirectResponse(url="/web/edit_incidents.html")

    # Convenience redirect: /edit.html → /web/edit.html
    @app.get("/edit.html", include_in_schema=False)
    def redirect_edit_html():
        return RedirectResponse(url="/web/edit.html")

    # Public FAQ page shortcuts
    @app.get("/faqs", include_in_schema=False)
    @app.get("/faqs.html", include_in_schema=False)
    @app.get("/faq", include_in_schema=False)
    def redirect_faqs_html():
        return RedirectResponse(url="/web/faqs.html")

    @app.get("/glossary", include_in_schema=False)
    @app.get("/glossary.html", include_in_schema=False)
    def redirect_glossary_html():
        return RedirectResponse(url="/web/glossary.html")

    @app.get("/videos", include_in_schema=False)
    @app.get("/videos.html", include_in_schema=False)
    def redirect_videos_html():
        return RedirectResponse(url="/web/videos.html")

    @app.get("/video-search", include_in_schema=False)
    @app.get("/video-search.html", include_in_schema=False)
    def redirect_video_search_html(request: Request):
        target = "/web/video-search.html"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(url=target)

    @app.get("/get-involved", include_in_schema=False)
    @app.get("/get-involved.html", include_in_schema=False)
    def redirect_get_involved_html(request: Request):
        target = "/web/get-involved.html"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(url=target)

    @app.get("/index.html", include_in_schema=False)
    @app.get("/web/index.html", include_in_schema=False)
    def redirect_index_html():
        return RedirectResponse(url="/web/faqs.html")

    # Removed 3 October 2026: the hub was built for the withdrawn Pampanito
    # audio tour.  Old links land on Pampanito's By boat section instead.
    @app.get("/web/pampanito-hub.html", include_in_schema=False)
    def redirect_pampanito_hub():
        return RedirectResponse(url="/web/faqs.html?boat=SS-383", status_code=301)

    # Removed 3 October 2026: the war patrol pages were machine-read from a
    # scanned Navy microfilm reel and then edited, with errors against the
    # scan; the index went with them, and so did the editor and the
    # /admin/patrol API that wrote them, so a save cannot rebuild them.
    # Registered ahead of the /web mount so these addresses land on Pampanito's
    # boat section.
    @app.get("/web/pampanito-patrols.html", include_in_schema=False)
    @app.get("/web/pampanito-patrol-1.html", include_in_schema=False)
    @app.get("/web/pampanito-patrol-2.html", include_in_schema=False)
    @app.get("/web/pampanito-patrol-3.html", include_in_schema=False)
    @app.get("/web/pampanito-patrol-4.html", include_in_schema=False)
    @app.get("/web/pampanito-patrol-5.html", include_in_schema=False)
    def redirect_pampanito_patrols():
        return RedirectResponse(url="/web/faqs.html?boat=SS-383", status_code=301)


    class _RevalidatingStaticFiles(StaticFiles):
        """Static files a browser must revalidate before reusing.

        StaticFiles sends ETag and Last-Modified but no Cache-Control, which
        leaves the browser to invent a freshness lifetime: roughly a tenth of
        the file's age. A page last deployed a day ago is therefore treated as
        fresh for a couple of hours, so a visitor who loaded it before a deploy
        keeps the stale copy and never asks us for the new one. That is how a
        change that shipped correctly can be invisible to the person who asked
        for it, with nothing wrong on the server to find.

        "no-cache" does not mean do not cache. It means revalidate first, which
        the ETag already answers with a 304 and almost no bytes. Images and
        fonts are left alone: they are replaced by adding a file, not by editing
        one in place.
        """

        _MUST_REVALIDATE = (".html", ".js", ".css", ".json")

        def file_response(self, full_path, *args, **kwargs):
            response = super().file_response(full_path, *args, **kwargs)
            if str(full_path).lower().endswith(self._MUST_REVALIDATE):
                response.headers["Cache-Control"] = "no-cache"
            return response

    app.mount("/web", _RevalidatingStaticFiles(directory=WEB_DIR, html=True), name="web")
ETERNAL_PATROL_IMAGE_DIR = os.path.join(WEB_DIR, "images", "extracted")

SHORTS_PATH = os.path.join(CORPORA_DIR, "dieselsubs_shorts_corpus.jsonl")
# Boats a record can be about, keyed by hull number.  A record's ``boat`` is its
# subject matter; ``museum_id`` is which participating museum owns or vets it.
# They are separate on purpose: Pampanito's records carry a boat and never a
# museum_id.  Hull numbers rather than names, because names repeat (Shark I and
# II) and are written several ways.  Static seed data, not curator-editable.
BOATS_PATH = os.path.join(CORPORA_DIR, "boats.jsonl")
# Fleet Type Submarine manual series (NAVPERS 16160-16169) — reference text,
# not museum-authored content, so it is read-only and deliberately absent from
# REQUIRED_CORPORA_FILES: the app runs normally without it.
FLEETSUB_MANUAL_PATH = os.path.join(CORPORA_DIR, "dieselsubs_fleetsub_manual.jsonl")
SUB_LOSSES_PATH = os.path.join(CORPORA_DIR, "dieselsubs_sub_losses_wwii.jsonl")
# Editable corpora — on Render these live on the persistent disk (/data) so
# that edits made on the live site survive redeploys. The bundled copy under
# corpora/ seeds the disk on first boot and is the fallback for local/dev runs
# (or when CORPORA_DIR is overridden, e.g. sample-content mode).
_using_nondefault_corpora = os.path.abspath(CORPORA_DIR) != os.path.abspath(DEFAULT_CORPORA_DIR)
_persistent_disk_available = (not _using_nondefault_corpora) and os.path.isdir(_RENDER_DATA_DIR)


def _editable_corpus_path(filename: str) -> str:
    """Return the read/write path for an editable corpus file.

    Prefers the Render persistent disk when available, seeding it from the
    bundled corpora copy the first time. Falls back to the bundled path for
    local development or sample-content mode, so on-site edits are never lost
    to a redeploy in production.
    """
    bundled = os.path.join(CORPORA_DIR, filename)
    if not _persistent_disk_available:
        return bundled
    disk_path = os.path.join(_RENDER_DATA_DIR, filename)
    if not os.path.exists(disk_path) and os.path.exists(bundled):
        import shutil
        shutil.copy2(bundled, disk_path)
        print(f"✅ Seeded persistent disk copy of {filename} from bundled corpora")
    elif filename == "videos.jsonl" and os.path.exists(disk_path) and os.path.exists(bundled):
        # If an empty persistent copy slipped in, recover from the bundled seed.
        # This is safe: only zero-byte files are replaced.
        try:
            if os.path.getsize(disk_path) == 0 and os.path.getsize(bundled) > 0:
                import shutil
                shutil.copy2(bundled, disk_path)
                print("✅ Recovered empty /data/videos.jsonl from bundled corpora/videos.jsonl")
        except OSError:
            pass
    return disk_path


def _editable_corpus_dir(dirname: str) -> str:
    """Return the directory for editable user uploads (images/docs).

    Like _editable_corpus_path, but for a directory of uploads rather than a
    single seeded file: on Render it lives on the persistent disk so uploaded
    files survive redeploys. The caller creates it via os.makedirs.
    """
    base = _RENDER_DATA_DIR if _persistent_disk_available else CORPORA_DIR
    path = os.path.join(base, dirname)
    if _persistent_disk_available:
        _seed_upload_dir(path, os.path.join(CORPORA_DIR, dirname))
    return path


def _seed_upload_dir(disk_dir: str, bundled_dir: str) -> None:
    """Fill a missing or empty upload folder on a new disk from the bundled copy.

    The single-file seeding above never covered folders, so a fresh disk (the
    staging service, 18 Oct 2026) had museum page attachment records whose files
    were absent, and the Cod header photo returned 404.  Only a missing or empty
    folder is filled: once a folder holds anything it belongs to the site, and
    a file deleted there (a photo withdrawn for rights, say) must not come back
    from the seed on the next restart.  Nothing is ever overwritten.
    """
    if not os.path.isdir(bundled_dir):
        return
    if os.path.isdir(disk_dir) and any(files for _, _, files in os.walk(disk_dir)):
        return
    import shutil
    copied = 0
    for root, _, files in os.walk(bundled_dir):
        for name in files:
            src = os.path.join(root, name)
            dest = os.path.join(disk_dir, os.path.relpath(src, bundled_dir))
            if os.path.exists(dest):
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(src, dest)
            copied += 1
    if copied:
        print(f"✅ Seeded {copied} file(s) into empty {disk_dir} from bundled corpora")


# Videos page.  Editable through the admin screens, so it lives on the persistent
# disk like every other corpus a human maintains: a video added on the live site
# has to survive the next redeploy.  The consequence is the usual one -- the
# bundled corpora/videos.jsonl seeds /data once and is ignored thereafter, so
# editing the committed file no longer changes production.  See
# docs/AddingVideos.md.
VIDEOS_PATH = _editable_corpus_path("videos.jsonl")
GLOSSARY_PATH = _editable_corpus_path("dieselsubs_glossary.jsonl")
FAQ_PATH = _editable_corpus_path("dieselsubs_faq_corpus.jsonl")
CATEGORIES_PATH = _editable_corpus_path("dieselsubs_faq_categories.jsonl")

# Visitor question log — persistent disk in production, repo root locally.
# Never goes in corpora/; refresh_seed.py blocks it explicitly.
ASK_LOG_PATH = (
    os.path.join(_RENDER_DATA_DIR, "ask_log.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "ask_log.jsonl")
)
_ask_log_lock = threading.Lock()
_ask_log_last_compact: float = 0.0


def _compact_ask_log() -> None:
    """Drop lines older than 12 months. Called at startup and at most once per day."""
    import datetime
    cutoff = (datetime.date.today() - datetime.timedelta(days=365)).isoformat()
    if not os.path.exists(ASK_LOG_PATH):
        return
    kept = []
    try:
        with open(ASK_LOG_PATH, "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    if json.loads(raw).get("date", "") >= cutoff:
                        kept.append(raw)
                except Exception:
                    kept.append(raw)
    except Exception:
        return
    tmp = ASK_LOG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(kept) + ("\n" if kept else ""))
    os.replace(tmp, ASK_LOG_PATH)


# A visitor sometimes types contact details into a question ("email me at ...").
# The log keeps the question, not the person, so these are replaced before the
# line is written.  Phone numbers are matched only in shapes no history question
# uses: ten-digit North American numbers and "+" international ones, so hull
# numbers (SS-383), years (1941-1945) and tonnages stay intact.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<![\w+])(?:\+\d[\d\s().-]{7,18}\d"
    r"|(?:1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-]?)\d{3}[\s.-]?\d{4})(?!\w)"
)


def _redact_contact(text: str) -> str:
    return _PHONE_RE.sub("[phone]", _EMAIL_RE.sub("[email]", text))


def _append_ask_log(q: str, faq_id: Optional[str], museum_id: str,
                    extra: Optional[Dict[str, Any]] = None) -> None:
    import datetime
    global _ask_log_last_compact
    today = datetime.date.today().isoformat()
    entry = {"q": _redact_contact(q[:500]), "faq_id": faq_id, "museum_id": museum_id, "date": today}
    entry.update(extra or {})
    line = json.dumps(entry, ensure_ascii=False)
    try:
        with _ask_log_lock:
            now = time.time()
            if now - _ask_log_last_compact > 86400:
                _compact_ask_log()
                _ask_log_last_compact = now
            with open(ASK_LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:
        print(f"[ASK_LOG] write failed: {exc}")


# Path for incidents corpus
INCIDENTS_PATH = _editable_corpus_path("incidents.jsonl")

# Whisper domain vocabulary prompt — persisted to a text file so it can be
# edited via the admin UI without touching source code.
_WHISPER_PROMPT_PATH = _editable_corpus_path("whisper_prompt.txt")
_WHISPER_PROMPT_DEFAULT = (
    "USS Pampanito, submarine, torpedo, periscope, conning tower, "
    "hot bunk, hot bunking, hot racking, watertight door, ballast tank, "
    "diesel engine, electric motor, sonar, hydrophone, deck gun, "
    "wardroom, galley, maneuvering room, engine room, forward torpedo room, "
    "after torpedo room, crew's mess, radio room, control room, "
    "snorkel, trim tank, bow plane, stern plane, "
    "Gato class, fleet submarine, war patrol, depth charge, "
    "skipper, officer of the deck, chief of the watch, "
    "WWII, World War Two, Pacific, Japanese, Navy"
)

def _load_whisper_prompt() -> str:
    try:
        text = open(_WHISPER_PROMPT_PATH, encoding="utf-8").read().strip()
        return text if text else _WHISPER_PROMPT_DEFAULT
    except FileNotFoundError:
        return _WHISPER_PROMPT_DEFAULT

_whisper_prompt_lock = threading.Lock()
_WHISPER_PROMPT: str = _load_whisper_prompt()

_incidents_cache: list[dict[str, Any]] | None = None

# Feature flag: keep demo fully local today; later, flip to true with funding.
USE_LLM = os.getenv("USE_LLM", "false").lower() in ("1", "true", "yes")


def _incident_sort_key(entry: dict[str, Any]) -> tuple[str, str, int]:
    date_value = str(entry.get("date_sort") or entry.get("date") or "").strip()
    name = str(entry.get("submarine_name") or "").strip().casefold()
    try:
        incident_id = int(entry.get("id") or 0)
    except (TypeError, ValueError):
        incident_id = 0
    return (date_value, name, incident_id)


def _normalize_incident_text(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").strip()


def _normalize_incident_date_sort(date_value: str) -> str:
    value = _normalize_incident_text(date_value)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    return ""


def _load_incidents() -> list[dict[str, Any]]:
    """Load incidents corpus from JSONL file."""
    global _incidents_cache
    if _incidents_cache is not None:
        return _incidents_cache

    if not os.path.exists(INCIDENTS_PATH):
        print(f"❌ File not found: {INCIDENTS_PATH}")
        _incidents_cache = []
        return _incidents_cache

    data: list[dict[str, Any]] = []
    with open(INCIDENTS_PATH, "r", encoding="utf-8-sig") as f:
        for i, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                raw_entry = json.loads(line)
            except Exception as e:
                print(f"⚠️ JSON parse error on line {i} in {INCIDENTS_PATH}: {e}")
                break
            if not isinstance(raw_entry, dict):
                continue
            entry = {
                "id": int(raw_entry.get("id") or 0),
                "date": _normalize_incident_text(raw_entry.get("date")),
                "date_sort": _normalize_incident_text(raw_entry.get("date_sort")),
                "submarine_name": _normalize_incident_text(raw_entry.get("submarine_name")),
                "hull_number": _normalize_incident_text(raw_entry.get("hull_number")),
                "incident_type": _normalize_incident_text(raw_entry.get("incident_type")),
                "description": _normalize_incident_text(raw_entry.get("description")),
                "casualties": _normalize_incident_text(raw_entry.get("casualties")),
                "status": _normalize_incident_text(raw_entry.get("status")),
                "era": _normalize_incident_text(raw_entry.get("era")),
                "notes": _normalize_incident_text(raw_entry.get("notes")),
            }
            entry["date_sort"] = entry["date_sort"] or _normalize_incident_date_sort(entry["date"])
            data.append(entry)
    print(f"✅ Loaded {len(data)} records from {os.path.basename(INCIDENTS_PATH)}")
    data.sort(key=_incident_sort_key)
    _incidents_cache = data
    return data


def _save_incidents() -> None:
    incidents = _load_incidents()
    tmp_path = INCIDENTS_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        for entry in incidents:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp_path, INCIDENTS_PATH)


def _next_incident_id(incidents: list[dict[str, Any]]) -> int:
    max_id = 0
    for entry in incidents:
        try:
            max_id = max(max_id, int(entry.get("id") or 0))
        except (TypeError, ValueError):
            continue
    return max_id + 1


def _apply_incident_payload(target: dict[str, Any], payload: dict[str, Any]) -> None:
    submarine_name = _normalize_incident_text(payload.get("submarine_name"))
    if not submarine_name:
        raise HTTPException(status_code=400, detail="submarine_name is required")

    target["submarine_name"] = submarine_name
    target["date"] = _normalize_incident_text(payload.get("date"))
    target["date_sort"] = _normalize_incident_date_sort(target["date"])
    target["hull_number"] = _normalize_incident_text(payload.get("hull_number"))
    target["incident_type"] = _normalize_incident_text(payload.get("incident_type"))
    target["description"] = _normalize_incident_text(payload.get("description"))
    target["casualties"] = _normalize_incident_text(payload.get("casualties"))
    target["status"] = _normalize_incident_text(payload.get("status"))
    target["era"] = _normalize_incident_text(payload.get("era"))
    target["notes"] = _normalize_incident_text(payload.get("notes"))


# ------------------------------------------------------------
# Incidents API endpoint
# ------------------------------------------------------------

@app.get("/api/incidents")
def get_incidents():
    """Return all submarine incidents."""
    return {"incidents": list(_load_incidents())}

# Groq key — used for Whisper transcription (whisper-large-v3-turbo, ~0.3s latency)
_GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

# ── Is the Groq key actually usable? ────────────────────────────────────────
# /health used to answer bool(_GROQ_API_KEY), which says a key is set and
# nothing about whether Groq accepts it. A revoked key therefore read as
# "transcription available", askthedocent.html believed it, and every visitor
# who pressed the microphone got a 500 instead of falling back to their
# browser's own speech recognition. The site advertised a feature it could not
# perform, and only a visitor could see it failing.
#
# So availability means "Groq took this key recently", not "a key exists".
_GROQ_PROBE_TTL = float(os.getenv("GROQ_PROBE_TTL_SECONDS", "900"))   # 15 minutes
_groq_lock = threading.Lock()
_groq_usable: bool | None = None      # None = never checked
_groq_checked_at = 0.0
_groq_last_error = ""


def _scrub_key(text: str) -> str:
    """Never let the key reach a log line, whatever an SDK puts in an error."""
    out = str(text)
    if _GROQ_API_KEY:
        out = out.replace(_GROQ_API_KEY, "***")
    return out


def _groq_mark(usable: bool, error: str = "", loud: bool = True) -> None:
    global _groq_usable, _groq_checked_at, _groq_last_error
    with _groq_lock:
        was = _groq_usable
        _groq_usable = usable
        _groq_checked_at = time.time()
        _groq_last_error = _scrub_key(error)[:300] if error else ""
    if loud and was is not usable:
        if usable:
            print("[TRANSCRIBE] Groq key accepted; transcription is available again")
        else:
            print("!" * 72)
            print("[TRANSCRIBE] GROQ KEY REJECTED. Server transcription is OFF and "
                  "/health now reports transcribe_available=false so the Ask page "
                  "falls back to browser speech recognition.")
            print(f"[TRANSCRIBE] Groq said: {_scrub_key(error)[:300]}")
            print("!" * 72)


def _groq_probe() -> bool:
    """Ask Groq whether it accepts the key, without spending a transcription.

    GET /models is the cheapest authenticated call Groq exposes, so a rejected
    key is discovered without uploading audio.
    """
    if not _GROQ_API_KEY:
        # No key configured is a deployment without transcription, which is the
        # normal state locally. Only a key that Groq refuses is worth shouting
        # about, because that one is a working feature that has stopped.
        _groq_mark(False, "GROQ_API_KEY not set", loud=False)
        return False
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {_GROQ_API_KEY}"},
            )
    except Exception as e:
        # A network failure is not a bad key. Leave whatever we last knew
        # standing rather than disabling a working feature over one timeout.
        print(f"[TRANSCRIBE] Groq probe could not reach the API: {_scrub_key(e)}")
        return _groq_usable is not False
    if resp.status_code == 200:
        _groq_mark(True)
        return True
    if resp.status_code in (401, 403):
        _groq_mark(False, f"HTTP {resp.status_code} from /models")
        return False
    print(f"[TRANSCRIBE] Groq probe returned HTTP {resp.status_code}; leaving availability unchanged")
    return _groq_usable is not False


def transcribe_available() -> bool:
    """Cached answer, rechecked when the cache is older than the TTL.

    Rechecking here rather than on a timer thread: /health is called by the Ask
    page on load, which is exactly when the answer matters, and a timer would
    poll Groq forever on a site nobody is visiting.
    """
    if not _GROQ_API_KEY:
        return False
    with _groq_lock:
        known = _groq_usable
        age = time.time() - _groq_checked_at
    if known is None or age > _GROQ_PROBE_TTL:
        return _groq_probe()
    return known


# One probe at boot, on a daemon thread so a slow or unreachable Groq cannot
# delay the first request. Everything after this reads the cached answer.
threading.Thread(target=_groq_probe, name="groq-probe", daemon=True).start()
_OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
_OPENAI_TTS_MODEL = os.getenv("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
_OPENAI_TTS_VOICE = os.getenv("OPENAI_TTS_VOICE", "alloy")
_OPENAI_TTS_CHAR_LIMIT = int(os.getenv("OPENAI_TTS_CHAR_LIMIT", "320"))
_OPENAI_TTS_RESPONSE_FORMAT = "wav"
_TTS_CACHE_DIR = _editable_corpus_dir("tts_cache")

# ── Historian contact email ────────────────────────────────────────────────
# Where the contact form delivers. No default: a personal address baked into a
# public repo is both an exposure and a trap, since a fork would silently
# mail this project's owner. Unset means the contact form logs instead of sends.
HISTORIAN_EMAIL = os.getenv("HISTORIAN_EMAIL", "").strip()
# Mail goes out through Resend's HTTP API (Irving, 2 November 2026).  Gmail
# SMTP refused logins from Render's addresses; HTTPS on 443 is not an SMTP port.
# MAIL_FROM is an address on a domain verified in Resend, for example
# "submarinedocent.org <notify@submarinedocent.org>".
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
MAIL_FROM = os.getenv("MAIL_FROM", "").strip()
RESEND_URL = "https://api.resend.com/emails"


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    data: List[Dict[str, Any]] = []
    print(f"Loading file: {path}")

    if not os.path.exists(path):
        print(f"❌ File not found: {path}")
        return data

    # utf-8-sig handles BOM if present
    with open(path, "r", encoding="utf-8-sig") as f:
        for i, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                data.append(json.loads(line))
            except Exception as e:
                print(f"⚠️ JSON parse error on line {i} in {path}: {e}")
                break

    print(f"✅ Loaded {len(data)} records from {os.path.basename(path)}")
    return data


print("Loading corpora...")
FAQ_ALL = load_jsonl(FAQ_PATH)

# Generated FAQ entries (der_, pam_, fix_) are drafts awaiting review in
# /admin/faqs; only faq_ entries have been accepted by a curator.  They were
# reaching answers anyway -- "what was hot bunking" returned der_116 at twenty
# times the score of any curated chunk -- while public_faqs() hides them from
# the browsable FAQ page, so /ask could cite an entry no visitor can look up.
#
# FAQ is therefore the answerable corpus.  FAQ_ALL is the whole file, and the
# admin screens and _save_faq_corpus() work from that: the review tool exists
# to show drafts, and rewriting the corpus from a filtered list would erase
# every draft from disk on the next save.
INCLUDE_GENERATED_FAQS = os.getenv("INCLUDE_GENERATED_FAQS", "").strip() == "1"


# fix_ chunks are hand-authored, not model-generated: every one carries a
# source of "dieselsubs.com FAQ" or "pampanito_docent", and several an
# authority_level of reference_faq.  They are answerable.
#
# They stay in _GENERATED_PREFIXES deliberately, so /admin/faqs still lists
# them and accept_faq() can still promote one to a faq_ id.  Removing them
# from that set would make them unreviewable and unacceptable, which is a
# bigger change than making them answerable.
_ANSWERABLE_FAQ_PREFIXES = ("faq_", "fix_")


def _retrievable_faq(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The FAQ entries /ask may answer from: curated and hand-fixed chunks."""
    if INCLUDE_GENERATED_FAQS:
        return list(entries)
    return [e for e in entries
            if (e.get("chunk_id") or "").startswith(_ANSWERABLE_FAQ_PREFIXES)]


FAQ = _retrievable_faq(FAQ_ALL)
_faq_dropped = len(FAQ_ALL) - len(FAQ)
if INCLUDE_GENERATED_FAQS:
    print(f"\u2705 FAQ: {len(FAQ)} chunks kept, 0 dropped "
          f"(INCLUDE_GENERATED_FAQS=1, generated drafts are answerable)")
else:
    from collections import Counter as _Counter
    _dropped_by_prefix = _Counter(
        (e.get("chunk_id") or "_").split("_")[0] + "_"
        for e in FAQ_ALL
        if not (e.get("chunk_id") or "").startswith(_ANSWERABLE_FAQ_PREFIXES)
    )
    _detail = ", ".join(f"{n} {pfx}" for pfx, n in sorted(_dropped_by_prefix.items())) or "none"
    print(f"\u2705 FAQ: {len(FAQ)} chunks kept, {_faq_dropped} dropped "
          f"({_detail}); set INCLUDE_GENERATED_FAQS=1 to answer from drafts too")

SHORTS = load_jsonl(SHORTS_PATH)
BOATS: Dict[str, Dict[str, Any]] = {
    str(b.get("hull") or "").strip(): b
    for b in (load_jsonl(BOATS_PATH) if os.path.exists(BOATS_PATH) else [])
    if str(b.get("hull") or "").strip()
}
CATEGORIES = load_jsonl(CATEGORIES_PATH)
FLEETSUB_MANUAL = load_jsonl(FLEETSUB_MANUAL_PATH)
SUB_LOSSES = load_jsonl(SUB_LOSSES_PATH)

# The manual corpus is an order of magnitude larger than everything else the
# app holds (roughly 2,200 chunks against ~760 of tour and FAQ combined), and
# it is 1946 Navy engineering prose rather than docent narration.  It is
# weighted well below every museum-authored source so it answers only what
# nothing else can.
FLEETSUB_MANUAL_WEIGHT = float(os.getenv("FLEETSUB_MANUAL_WEIGHT", "0.5"))

# The manual no longer answers visitors (Irving, 20 December 2026): of the
# four questions it answered between October and December, none was answered
# well ("Was it noisy?" got a distilling plant's noisy compressor).  A question
# no record answers now gets FALLBACK_ANSWER, and the docents see it in the log.
# MANUAL_ANSWERS=1 restores the old behaviour.  Admins can still search the
# manual at /admin/manual-search.
#
# The manual is still searched, and still ranks: when it comes first, no
# record answers well enough.  Taking it out of the search was measured on
# 20 December 2026 and rejected: 7 of the 9 logged questions it had answered
# then went to an unrelated record ("How loud was it?" to "What happened to
# the USS Pampanito?").  So it ranks as before and /ask shows the fallback.
MANUAL_ANSWERS = os.getenv("MANUAL_ANSWERS", "0").strip().lower() in ("1", "true", "yes", "on")

# Submarine Losses WWII corpus — memorial/historical reference.  Small corpus
# (9 chunks: dedication, introduction, notes, lost-sub list).  Weighted same as
# fleet manual since it's primary-source government text, not docent narration.
SUB_LOSSES_WEIGHT = float(os.getenv("SUB_LOSSES_WEIGHT", "0.5"))
print(f"Loaded: {len(FAQ)} faq, {len(SHORTS)} shorts chunks, {len(CATEGORIES)} categories")



# Every historian message is kept on the disk before any send is tried, so a
# crash or a hung mail server loses nothing (Irving, 31 October 2026).  Until
# then only messages that failed to send were kept, and before 30 October not
# even those.  Recordings go in the folder beside it.  Private visitor data:
# never copied into corpora/.
CONTACT_MESSAGES_PATH = (
    os.path.join(_RENDER_DATA_DIR, "contact_messages.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "contact_messages.jsonl")
)
CONTACT_MESSAGES_AUDIO_DIR = os.path.splitext(CONTACT_MESSAGES_PATH)[0] + "_audio"

# Every message nobody was emailed about, from either form, with the reason:
# the list to read when email is down (30 October 2026; the contact form joined
# it 31 October).  Each line stands alone.  A recording is not copied again: its
# audio_file names the file in CONTACT_MESSAGES_AUDIO_DIR.
CONTACT_FAILURES_PATH = (
    os.path.join(_RENDER_DATA_DIR, "contact_failures.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "contact_failures.jsonl")
)

# "Name" <a@b.c> forms and anything with whitespace are refused: the value goes
# into a mail header, and a visitor-typed newline there would add headers.
_REPLY_TO_RE = re.compile(r"[^@\s<>,;\"']+@[^@\s<>,;\"']+\.[^@\s<>,;\"']+")


def _resend_post(payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST one email to Resend; the response JSON.  Replaced in tests."""
    # A timeout, so a mail service that never answers cannot hold the request
    # open; the message is already on the disk either way.
    resp = httpx.post(RESEND_URL, json=payload, timeout=30, headers={
        "Authorization": f"Bearer {RESEND_API_KEY}",
        "User-Agent": "submarinedocent.org"})
    resp.raise_for_status()
    return resp.json()


def _send_site_email(subject: str, body: str, reply_to: str = "",
                     attachment: Optional[Tuple[bytes, str, str]] = None) -> str:
    """Email HISTORIAN_EMAIL.  Returns "" when sent, otherwise why it was not.

    attachment is (bytes, maintype/subtype, filename).
    """
    if not RESEND_API_KEY or not MAIL_FROM:
        return "RESEND_API_KEY or MAIL_FROM not set"
    if not HISTORIAN_EMAIL:
        return "HISTORIAN_EMAIL not set"
    payload: Dict[str, Any] = {"from": MAIL_FROM, "to": [HISTORIAN_EMAIL],
                               "subject": subject, "text": body}
    if reply_to and _REPLY_TO_RE.fullmatch(reply_to):
        payload["reply_to"] = reply_to
    if attachment:
        data, ctype, filename = attachment
        payload["attachments"] = [{"filename": filename, "content_type": ctype,
                                   "content": base64.b64encode(data).decode("ascii")}]
    try:
        result = _resend_post(payload)
    except httpx.HTTPStatusError as e:
        return f"send failed: HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"send failed: {type(e).__name__}: {e}"
    if not result.get("id"):
        return f"send failed: no id in Resend's reply: {str(result)[:300]}"
    return ""


# At most this many visitor-message emails per clock hour (UTC), both forms
# together (Irving, 31 October 2026).  Past it every message is still kept and
# listed as unsent, and one email at the top of the next hour says how many
# waited.  That summary goes out then rather than at the moment of pausing,
# when the count would always be one.  Held in memory: a restart starts the
# hour again, and the unsent list on the disk keeps every held message.
NOTIFY_CAP_PER_HOUR = int(os.getenv("NOTIFY_CAP_PER_HOUR", "20"))
_notify_lock = threading.Lock()
_notify_hour = -1
_notify_sent = 0
_notify_held: Dict[int, int] = {}  # paused hour -> messages held; popped by its summary
_notify_now = time.time  # replaced in tests


def _hour_label(hour: int) -> str:
    return time.strftime("%H:00 UTC on %d %B %Y", time.gmtime(hour * 3600))


def _send_paused_summary(hour: int, held: int) -> None:
    """The one email for a paused hour: how many messages waited."""
    reason = _send_site_email(
        "submarinedocent.org notifications paused: "
        f"{held} message{'s' if held != 1 else ''} waiting",
        f"Visitor-message emails stopped after {NOTIFY_CAP_PER_HOUR} in the hour "
        f"from {_hour_label(hour)}.\n\n"
        f"{held} more message{'s' if held != 1 else ''} arrived in that hour and "
        f"{'were' if held != 1 else 'was'} not emailed. Every one is saved on the "
        "site and listed in contact_failures.jsonl with the reason "
        "\"notification cap\".\n\nNotifications have resumed.",
    )
    if reason:
        print(f"[CONTACT] paused-hour summary not emailed: {reason}")


def _notify_historian(subject: str, body: str, reply_to: str = "",
                      attachment: Optional[Tuple[bytes, str, str]] = None) -> str:
    """_send_site_email under the hourly cap.  "" when sent, else why not."""
    global _notify_hour, _notify_sent
    hour = int(_notify_now() // 3600)
    with _notify_lock:
        if hour != _notify_hour:
            _notify_hour, _notify_sent = hour, 0
        if _notify_sent >= NOTIFY_CAP_PER_HOUR:
            _notify_held[hour] = _notify_held.get(hour, 0) + 1
            if _notify_held[hour] == 1:
                # Fires at the top of the next hour and reads the final count.
                delay = (hour + 1) * 3600 - _notify_now()
                timer = threading.Timer(max(delay, 0), _flush_paused_hour, args=(hour,))
                timer.daemon = True
                timer.start()
            return (f"notification cap: {NOTIFY_CAP_PER_HOUR} emails this hour; "
                    f"paused until {_hour_label(hour + 1)}")
        _notify_sent += 1
    return _send_site_email(subject, body, reply_to=reply_to, attachment=attachment)


def _flush_paused_hour(hour: int) -> None:
    with _notify_lock:
        held = _notify_held.pop(hour, 0)
    if held:
        _send_paused_summary(hour, held)


def _append_jsonl(path: str, entry: Dict[str, Any], label: str) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[CONTACT] could not write {label}: {e}")


def _record_unsent(form: str, reason: str, entry: Dict[str, Any]) -> None:
    """Add a message nobody was emailed about to CONTACT_FAILURES_PATH."""
    import datetime
    print(f"[CONTACT] {form} message not emailed: {reason}")
    _append_jsonl(CONTACT_FAILURES_PATH, {
        "failed_at": datetime.datetime.utcnow().isoformat() + "Z",
        "form": form,
        "reason": reason,
        **entry,
    }, "unsent message")


# Longest text each visitor form field keeps.  The contact form's own limits
# are 120, 200 and 4,000 characters; these are the server's, for callers that
# skip the page.
CONTACT_MAX_QUESTION = 4000
CONTACT_MAX_RESPONSE = 1000
FEEDBACK_MAX = {"name": 200, "email": 320, "message": 4000,
                "question": 1000, "answer": 20000, "comment": 4000}


@app.post("/contact")
async def contact(
    request: Request,
    question_text: str = Form(""),
    visitor_response: str = Form(""),
    lang: str = Form("en"),
    audio: Optional[UploadFile] = File(None),
):
    """Receive a visitor question + contact response, keep it, and email the historian."""
    import datetime
    import uuid
    _rate_check(request, "message", RATE_DETAIL_MESSAGE)
    # Shortened rather than refused: this arrives from the spoken flow on the
    # Ask page, where a refusal would never reach the visitor.
    question = question_text.strip()[:CONTACT_MAX_QUESTION]
    visitor_response = visitor_response.strip()[:CONTACT_MAX_RESPONSE]

    lang_label = {
        "en": "English", "fr": "French", "de": "German",
        "es": "Spanish", "zh": "Chinese", "ja": "Japanese",
    }.get(lang, lang)

    body = (
        f"Tour language: {lang_label}\n\n"
        f"Visitor question (as heard in {lang_label}):\n{question}\n\n"
        f"Visitor contact info:\n{visitor_response}"
    )
    print(f"[CONTACT] {body}")

    audio_bytes = (await audio.read(TRANSCRIBE_MAX_AUDIO_BYTES + 1)) if audio else b""
    if len(audio_bytes) > TRANSCRIBE_MAX_AUDIO_BYTES:
        # Keep the message; drop a recording too long to have come from the page.
        audio_bytes = b""
    audio_ext = "mp4" if audio and "mp4" in (audio.content_type or "") else "webm"
    ts = datetime.datetime.utcnow().isoformat() + "Z"
    entry = {
        "ts": ts,
        "id": uuid.uuid4().hex[:12],
        "lang": lang,
        "question": question,
        "visitor_response": visitor_response,
        "body": body,
        "audio_file": None,
    }
    # Kept first, before any send.
    if audio_bytes:
        name = f"{ts[:19].replace(':', '')}-{entry['id']}.{audio_ext}"
        try:
            os.makedirs(CONTACT_MESSAGES_AUDIO_DIR, exist_ok=True)
            with open(os.path.join(CONTACT_MESSAGES_AUDIO_DIR, name), "wb") as f:
                f.write(audio_bytes)
            entry["audio_file"] = name
        except Exception as e:
            print(f"[CONTACT] could not keep recording: {e}")
    _append_jsonl(CONTACT_MESSAGES_PATH, entry, "historian message")

    # The contact box is free text; _send_site_email makes it the Reply-To only
    # when the whole value passes the contact form's address check.
    reason = _notify_historian(
        "submarinedocent.org visitor question", body, reply_to=visitor_response,
        attachment=(audio_bytes, f"audio/{audio_ext}", f"question.{audio_ext}") if audio_bytes else None,
    )
    if not reason:
        return {"status": "sent"}
    _record_unsent("historian", reason, entry)
    if reason.startswith("send failed"):
        return {"status": "error", "detail": reason}
    if reason.startswith("notification cap"):
        note = "Saved; email notifications are paused for this hour."
    elif reason.startswith("RESEND"):
        note = "Set RESEND_API_KEY and MAIL_FROM to enable email."
    else:
        note = "Set HISTORIAN_EMAIL to enable delivery."
    return {"status": "logged", "note": note}


@app.get("/healthz")
def healthz():
    """Render's health check (Irving, 27 December 2026).

    Answers "ok" and nothing else: no corpus, no disk, no outside service.
    /health calls Groq when its cached answer is stale, and a hung Groq makes
    that take 8 seconds, past Render's 5-second limit, so a Groq outage would
    read to Render as this site being down.  Keep this route free of any work
    that can fail or wait for reasons other than the process being up.
    """
    return PlainTextResponse("ok", headers={"Cache-Control": "no-store"})


class _QuietHealthCheckLog(logging.Filter):
    """Drop successful /healthz lines from uvicorn's access log (Irving, 28 Dec 2026).

    Render calls /healthz about every 5 seconds, which would bury real requests.
    Only a 2xx answer to /healthz is dropped: a 4xx or 5xx, any other path, and
    any line not shaped like uvicorn's access record still reach the log, so a
    failing health check stays visible.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            path, status = str(args[2]).split("?", 1)[0], args[4]
            if path == "/healthz" and isinstance(status, int) and 200 <= status < 300:
                return False
        return True


# uvicorn sets up its loggers before it imports this module, so a filter added
# here stays in place.  Added once, however many times the module is loaded.
_access_logger = logging.getLogger("uvicorn.access")
if not any(isinstance(f, _QuietHealthCheckLog) for f in _access_logger.filters):
    _access_logger.addFilter(_QuietHealthCheckLog())


@app.get("/health")
def health():
    return {
        "status": "ok",
        "use_llm": USE_LLM,
        "rate_limits": _rate_limits_on(),
        "sample_content_mode": SAMPLE_CONTENT_MODE,
        "auto_sample_fallback": AUTO_SAMPLE_FALLBACK,
        # Probed, not assumed: see transcribe_available(). A key that Groq has
        # revoked must read as unavailable, or the Ask page keeps offering a
        # microphone that returns a 500.
        "transcribe_available": transcribe_available(),
        "tts_available": bool(_OPENAI_API_KEY),
        "faq_chunks": len(FAQ),
        # Answerable count above, whole file below, plus the gate that
        # separates them.  scripts/compare_gate.py reads these three to refuse
        # a prediction against a corpus or a gate setting that is not the one
        # this deployment is actually running.
        "faq_chunks_total": len(FAQ_ALL),
        "include_generated_faqs": INCLUDE_GENERATED_FAQS,
        "shorts_chunks": len(SHORTS),
        "fleetsub_manual_chunks": len(FLEETSUB_MANUAL),
        "sub_losses_chunks": len(SUB_LOSSES),
        "corpora_dir": CORPORA_DIR,
    }


def _trim_tts_text(text: str, limit: int = _OPENAI_TTS_CHAR_LIMIT) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned.rfind(". ", 0, limit)
    if cut >= 200:
        return cleaned[:cut + 1].strip()
    return cleaned[:limit].strip()


def _tts_cache_path(text: str, lang: str, instructions: str, cache_key: str = "") -> str:
    os.makedirs(_TTS_CACHE_DIR, exist_ok=True)
    cache_hint = cache_key.strip()
    cache_basis = f"{cache_hint}\n{text}" if cache_hint else text
    cache_key = hashlib.sha256(
        "\n".join([
            _OPENAI_TTS_MODEL,
            _OPENAI_TTS_VOICE,
            _OPENAI_TTS_RESPONSE_FORMAT,
            lang,
            instructions,
            cache_basis,
        ]).encode("utf-8")
    ).hexdigest()
    return os.path.join(_TTS_CACHE_DIR, f"{cache_key}.{_OPENAI_TTS_RESPONSE_FORMAT}")


# Spoken answers are signed.  Until 27 November 2026 /tts spoke any text sent
# to it on the site's OpenAI key, so anyone could use the site as a free
# text-to-speech service and fill /data with clips.  Now /ask returns the text
# to speak with an HMAC over it and its cache key, and /tts speaks only text
# carrying a valid one.  A token never expires: replaying one gets the cached
# clip, which costs nothing.  Without TTS_SIGNING_KEY set, a random key is made
# at start-up, so a page loaded before a restart loses its speak button for
# the answer on screen and gets a fresh token with its next question.
_TTS_SIGNING_KEY = (os.getenv("TTS_SIGNING_KEY", "").encode() or secrets.token_bytes(32))
_TTS_LANG_LABELS = {
    "en": "English", "fr": "French", "de": "German",
    "es": "Spanish", "zh": "Chinese", "ja": "Japanese",
}
_HTML_MARKUP_RE = re.compile(r"</?(?:p|br|em|strong|ul|ol|li|div|span)\b", re.I)
NO_SOURCE_ANSWER = "I don’t have that detail in the reference material I’m using."


def _tts_instructions(lang: str) -> str:
    return (
        f"Speak in clear, natural {_TTS_LANG_LABELS.get(lang, 'English')} with a calm museum-docent tone. "
        "Avoid sounding synthetic, rushed, or overly animated."
    )


def _tts_token(text: str, cache_key: str) -> str:
    return hmac.new(_TTS_SIGNING_KEY, f"{cache_key}\n{text}".encode("utf-8"), hashlib.sha256).hexdigest()


def _speech_for(result: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The text the Ask page speaks for this answer, with its cache key and token.

    The same text the page used to derive itself from answer_short: tags
    removed when the answer is HTML, line breaks flattened when it is not, then
    trimmed to the spoken length.
    """
    answer = result.get("answer_short") or ""
    if _HTML_MARKUP_RE.search(answer):
        answer = html.unescape(re.sub(r"<[^>]+>", "", answer))
    else:
        answer = re.sub(r"\n+", " ", answer)
    text = _trim_tts_text(answer.replace("\xa0", " ").strip())
    if not text:
        return None
    cites = result.get("citations") or [{}]
    source_id, chunk_id = cites[0].get("source_id"), cites[0].get("chunk_id")
    if result.get("faq_id"):
        cache_key = f"faq:{result['faq_id']}:en"
    elif source_id and chunk_id:
        cache_key = f"{source_id}:{chunk_id}:en"
    else:
        cache_key = ""
    return {"text": text, "cache_key": cache_key, "token": _tts_token(text, cache_key)}


async def _generate_tts(text: str, instructions: str, cache_path: str) -> bytes:
    """Ask OpenAI for the clip and keep it in the cache.  Raises HTTPException."""
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                "https://api.openai.com/v1/audio/speech",
                headers={
                    "Authorization": f"Bearer {_OPENAI_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": _OPENAI_TTS_MODEL,
                    "voice": _OPENAI_TTS_VOICE,
                    "input": text,
                    "instructions": instructions,
                    "response_format": _OPENAI_TTS_RESPONSE_FORMAT,
                },
            )
    except Exception as e:
        print(f"[TTS] OpenAI TTS error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    if resp.status_code >= 400:
        detail = resp.text[:500] if resp.text else "OpenAI TTS request failed"
        raise HTTPException(status_code=502, detail=detail)
    tmp_path = f"{cache_path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "wb") as f:
        f.write(resp.content)
    os.replace(tmp_path, cache_path)
    return resp.content


@app.post("/tts")
async def synthesize_speech(request: Request, payload: dict):
    """Speak an answer /ask produced, from the cache when it can."""
    if not _OPENAI_API_KEY:
        raise HTTPException(status_code=503, detail="TTS not available: OPENAI_API_KEY not set")

    text = _trim_tts_text(str(payload.get("text") or ""))
    if not text:
        raise HTTPException(status_code=400, detail="No text provided")
    cache_hint = str(payload.get("cache_key") or "").strip()
    token = str(payload.get("token") or "")
    if not hmac.compare_digest(token.encode(), _tts_token(text, cache_hint).encode()):
        raise HTTPException(status_code=403, detail="Only answers from Ask the Docent can be spoken.")

    lang = str(payload.get("lang") or "en").strip().lower()
    if lang not in _TTS_LANG_LABELS:
        lang = "en"
    instructions = _tts_instructions(lang)
    cache_path = _tts_cache_path(text, lang, instructions, cache_hint)
    if os.path.exists(cache_path):
        return FileResponse(cache_path, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    # Only a new clip costs money, so only a new clip is counted.
    _rate_check(request, "tts", RATE_DETAIL_TTS, site_wide=True)
    audio = await _generate_tts(text, instructions, cache_path)
    return Response(content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


def _tts_warm_items() -> List[Tuple[str, Dict[str, str]]]:
    """Every spoken answer that is the same whatever the question.

    A record's answer is its whole body (synthesize_extractive), so each FAQ
    and short has exactly one spoken text; checked for all 377 FAQs on 27
    November 2026.  The two refusals are fixed sentences.  Answers quoted from
    the manual or the losses list are built from the question's words and
    cannot be known in advance, so they are not here.
    """
    items: List[Tuple[str, Dict[str, str]]] = []
    for chunks, source in ((FAQ, "dieselsubs_faq"), (SHORTS, "dieselsubs_shorts")):
        for ch in chunks:
            cid = str(ch.get("chunk_id") or "")
            if source == "dieselsubs_faq" and not cid.startswith(("faq_", "fix_")):
                continue
            # The pinned path in /ask: the record's own title is the question.
            speech = _speech_for(synthesize_extractive(question_text=ch.get("title") or "",
                                                       hits=[(1.0, ch, source)]))
            if speech:
                items.append((cid, speech))
    for label, text in (("fallback", FALLBACK_ANSWER), ("no_source", NO_SOURCE_ANSWER)):
        speech = _speech_for({"answer_short": text})
        if speech:
            items.append((label, speech))
    return items


@app.post("/admin/tts-warm")
async def admin_tts_warm(limit: int = 20):
    """Generate up to `limit` missing clips; call again until remaining is 0.

    Admin only (the /admin/ prefix).  Not counted against the visitor caps.
    Batches keep each call well inside a request timeout.
    """
    if not _OPENAI_API_KEY:
        raise HTTPException(status_code=503, detail="TTS not available: OPENAI_API_KEY not set")
    limit = max(1, min(int(limit), 50))
    instructions = _tts_instructions("en")
    items = _tts_warm_items()
    cached = generated = remaining = 0
    failed: List[Dict[str, Any]] = []
    for label, speech in items:
        path = _tts_cache_path(speech["text"], "en", instructions, speech["cache_key"])
        if os.path.exists(path):
            cached += 1
            continue
        if generated >= limit:
            remaining += 1
            continue
        try:
            await _generate_tts(speech["text"], instructions, path)
            generated += 1
        except HTTPException as e:
            failed.append({"id": label, "status": e.status_code})
    return JSONResponse({"items": len(items), "already_cached": cached, "generated": generated,
                         "failed": failed, "remaining": remaining},
                        headers={"Cache-Control": "no-store"})


@app.get("/admin/client-ip")
def admin_client_ip(request: Request):
    """What the rate limits key on for this caller, and where it came from.

    For checking after a deploy that visitors are told apart: if `resolved` is
    an edge server's address, every visitor shares one count.  Admin only;
    nothing is stored.
    """
    trusted = request.headers.get(CLIENT_IP_HEADER, "").strip()
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    source = CLIENT_IP_HEADER if trusted else ("x-forwarded-for" if forwarded else "connection peer")
    names = sorted(k for k in request.headers.keys()
                   if "forward" in k or k.startswith(("cf-", "true-client", "x-real")))
    return JSONResponse({
        "resolved": _client_ip(request),
        "source": source,
        "x_forwarded_for": forwarded,
        "trusted_proxy_hops": TRUSTED_PROXY_HOPS,
        "client_ip_header": CLIENT_IP_HEADER,
        "address_headers_present": names,
        "peer": request.client.host if request.client else None,
    }, headers={"Cache-Control": "no-store"})


@app.post("/transcribe")
async def transcribe_audio(
    request: Request,
    audio: UploadFile = File(...),
    lang: str = Form("en"),
):
    """Transcribe visitor speech using Groq Whisper (whisper-large-v3-turbo).
    Accepts any audio format MediaRecorder can produce (webm, mp4, ogg).
    Returns {transcript: str}.
    """
    if not _GROQ_API_KEY:
        raise HTTPException(status_code=503, detail="Transcription not available: GROQ_API_KEY not set")
    if not transcribe_available():
        # 503 rather than 500: this is "we cannot do this", not "we broke".
        raise HTTPException(
            status_code=503,
            detail="Transcription is unavailable: the speech service rejected this server's credentials.",
        )

    audio_bytes = await audio.read(TRANSCRIBE_MAX_AUDIO_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio")
    if len(audio_bytes) > TRANSCRIBE_MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail=RATE_DETAIL_TRANSCRIBE)
    _rate_check(request, "transcribe", RATE_DETAIL_TRANSCRIBE, site_wide=True)

    ct = (audio.content_type or "").lower()
    if "mp4" in ct or "mpeg" in ct:
        ext = "mp4"
    elif "ogg" in ct:
        ext = "ogg"
    elif "wav" in ct:
        ext = "wav"
    else:
        ext = "webm"

    buf = io.BytesIO(audio_bytes)
    buf.name = f"audio.{ext}"  # openai client uses the name for format detection

    lang_map = {"en": "en", "fr": "fr", "de": "de", "es": "es", "zh": "zh", "ja": "ja"}
    whisper_lang = lang_map.get(lang, "en")

    try:
        from openai import AsyncOpenAI
        client = AsyncOpenAI(
            api_key=_GROQ_API_KEY,
            base_url="https://api.groq.com/openai/v1",
        )
        # Domain prompt biases Whisper toward submarine/Pampanito vocabulary,
        # reducing mishearings of specialist terms (e.g. "bunk" → "punk").
        result = await client.audio.transcriptions.create(
            model="whisper-large-v3-turbo",
            file=buf,
            language=whisper_lang,
            prompt=_WHISPER_PROMPT,
        )
        transcript = (result.text or "").strip()
        print(f"[TRANSCRIBE] '{transcript[:80]}'")
        # A success is also evidence: a replaced key starts working here without
        # waiting for the probe TTL to expire.
        _groq_mark(True)
        return {"transcript": transcript}
    except Exception as e:
        detail = _scrub_key(e)
        status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
        if status in (401, 403) or "invalid_api_key" in detail or "Invalid API Key" in detail:
            # Learn from it: the next /health tells the page to fall back instead
            # of offering a microphone that cannot work.
            _groq_mark(False, detail)
            raise HTTPException(
                status_code=503,
                detail="Transcription is unavailable: the speech service rejected this server's credentials.",
            )
        print(f"[TRANSCRIBE] Groq Whisper error: {detail}")
        raise HTTPException(status_code=500, detail="Transcription failed.")


# ------------------------------------------------------------
# Retrieval: robust token overlap + intent gating
# ------------------------------------------------------------

STOPWORDS = {
    "the", "a", "an", "what", "were", "was", "is", "are", "of", "on", "in",
    "to", "and", "for", "some", "between", "did", "do", "does", "you",
    "it", "that", "this", "with", "as", "at", "by", "from", "about",
    "whats", "what's", "difference", "please", "tell", "me",
    # common filler words that appear everywhere and create false score matches
    "any", "there", "than", "other",
    # question / wh- words that carry no domain meaning on their own
    # NOTE: "why" is intentionally NOT here — it drives is_why_question intent detection
    "where", "how", "when", "who", "which", "whose", "whom",
    # directional/location words too common on a submarine to be useful signals
    "after", "forward",
    # context-universal words: every chunk is about a submarine/boat
    "submarine", "boat", "sub",
    # ultra-generic verbs / pronouns with no domain signal
    "got", "get", "gets", "gotten",
    # prepositions with no domain meaning
    "into", "onto", "upon", "within", "without", "through", "throughout",
    # NOTE: "happened" / "happen" intentionally NOT here — they disambiguate
    # "what happened to X?" questions from generic "where is X?" questions.
    "someone", "something", "somebody", "anyone", "anything",
    "people", "person", "things", "thing",
    # generic auxiliary / modal verbs with no domain signal
    "could", "would", "should", "had", "have", "has", "if", "its", "been",
    # all content is WWII-era so these words match everything equally
    "world", "war", "ii",
}


# Words that carry no signal in this corpus.  Dropped from the question and from
# FAQ titles when scoring, but kept when they are all a question has left
# ("What did U. S. submarines do in WW2?"), so nothing that answered before
# now refuses.  Body text keeps them.  Added 1 Oct 2026 after a 99-question
# paraphrase battery: 51/99 before, 62/99 after, self-retrieval 386/386 both.
SOFT_STOPWORDS = {"submarines", "boats", "subs", "they", "them", "their",
                  "these", "those", "mean", "means", "ww2", "wwii",
                  "his", "her", "hers", "him", "she", "our", "your", "yours",
                  "my", "mine", "we", "us",
                  # "What was the temperature and humidity like ...?": filler
                  # in "what was X like", added 6 October 2026.
                  "like"}


def tokenize(text: str, keep_soft: bool = True) -> List[str]:
    # overlap_score() tokenizes every record's text for every question: about
    # 10,000 calls per question, three quarters of /ask's time (27 November
    # 2026, measured).  The result depends only on the text, so it is cached by
    # the text itself; an edited record is new text and simply misses.  A fresh
    # list is returned each time because callers filter and extend it.
    return list(_tokenize_cached(text or "", keep_soft))


@functools.lru_cache(maxsize=32768)
def _tokenize_cached(text: str, keep_soft: bool) -> Tuple[str, ...]:
    return tuple(_tokenize_uncached(text, keep_soft))


def _tokenize_uncached(text: str, keep_soft: bool = True) -> List[str]:
    text = (text or "").lower()
    # Preserve known hyphenated terms before stripping punctuation
    text = re.sub(r"\bv-mail\b", "vmail", text)
    text = re.sub(r"\bjn-25\b", "jn25", text)
    # keep numbers (Mark 14 / Mark 18), strip punctuation
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    # keep tokens longer than 2 chars, OR 2-char pure numbers (e.g. "14", "18")
    toks = [t for t in text.split() if t not in STOPWORDS and (len(t) > 2 or (len(t) == 2 and t.isdigit()))]
    if not keep_soft:
        toks = [t for t in toks if t not in SOFT_STOPWORDS]
    return toks


# Compartment phrases where a word that is normally meaningful (e.g. "battery",
# "room") is being used purely as a location name.  When the raw query contains
# one of these phrases we drop the ambiguous word from the query tokens so it
# doesn't match unrelated corpus content (e.g. "battery" → electrical cells).
_COMPARTMENT_AMBIGUOUS_TOKENS: List[Tuple[re.Pattern, str]] = [
    # The two "battery" rules were removed on 22 September 2026.  They dropped
    # the token "battery" from any question naming the after or forward
    # battery, to stop it pulling storage-cell chunks when the visitor meant
    # the compartment.  That mattered while the tour corpus carried
    # compartment-tagged chunks; it does not now.  What it did instead was
    # empty the token list for "What is in the after battery?", whose only
    # surviving token was "battery", so nothing could score and the question
    # returned no answer at all.
    # "hot" in "hot bunk/bunking" means the practice, not temperature
    (re.compile(r"\bhot[\s-]bunk", re.I), "hot"),
]


def remove_compartment_noise(tokens: List[str], raw_query: str) -> List[str]:
    """Drop tokens that are ambiguous location words in this raw query context."""
    drop: set = set()
    for pattern, ambiguous_tok in _COMPARTMENT_AMBIGUOUS_TOKENS:
        if pattern.search(raw_query):
            drop.add(ambiguous_tok)
    if not drop:
        return tokens
    return [t for t in tokens if t not in drop]


# Maps query-phrase patterns to corpus compartment_id values.
# When the visitor names a compartment in their question, tour chunks from
# that compartment get a strong scoring boost so we don't accidentally
# answer about the wrong location.
_COMPARTMENT_QUERY_MAP: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bafter\s+battery\b", re.I),          "after_battery"),
    (re.compile(r"\bforward\s+battery\b", re.I),         "forward_battery"),
    (re.compile(r"\bafter\s+torpedo\b", re.I),           "after_torpedo_room"),
    (re.compile(r"\bforward\s+torpedo\b", re.I),         "forward_torpedo_room"),
    (re.compile(r"\bconning\s+tower\b", re.I),           "conning_tower"),
    (re.compile(r"\bcontrol\s+room\b", re.I),            "control_room"),
    (re.compile(r"\bengine\s+room\b", re.I),             "engine_room"),
    (re.compile(r"\bafter\s+deck\b|\bafterdeck\b", re.I), "after_deck"),
    (re.compile(r"\bforward\s+deck\b|fore\s+deck\b|\bforedeck\b", re.I), "forward_deck"),
    (re.compile(r"\bforward\s+engine\b", re.I),          "forward_engine_room"),
    (re.compile(r"\bafter\s+engine\b", re.I),            "after_engine_room"),
    (re.compile(r"\bward\s*room\b", re.I),               "wardroom"),
    (re.compile(r"\bgalley\b", re.I),                    "galley"),
    (re.compile(r"\bknife\s+&\s+fork\b|\bdining\b", re.I), "wardroom"),
    # Topside is the whole main deck and superstructure rather than one end of
    # it, so it is its own id: forward_deck and after_deck each name half.
    (re.compile(r"\btopside\b", re.I),                  "topside"),
    (re.compile(r"\b(?:maneuvering|manoeuvring)\s+room\b", re.I), "maneuvering_room"),
]


def detect_compartment_in_query(raw_query: str) -> Optional[str]:
    """Return the corpus compartment_id named in the query, or None.
    If multiple compartments are mentioned (comparison query), return None
    so the boost isn't applied unfairly to one side."""
    matches = [cid for pattern, cid in _COMPARTMENT_QUERY_MAP if pattern.search(raw_query)]
    if len(matches) == 1:
        return matches[0]
    return None


# Synonym expansion applied to query tokens before scoring.
# Maps a query word to extra tokens that count as a match in the corpus.
QUERY_SYNONYMS: Dict[str, List[str]] = {
    "eat":    ["ate", "eaten", "eating", "food", "meal", "meals", "galley", "mess", "chow", "cook", "cooks", "cooked", "dining", "breakfast", "lunch", "dinner"],
    "ate":    ["eat", "eaten", "food", "meal", "meals", "galley", "mess", "chow"],
    "food":   ["eat", "ate", "meal", "meals", "galley", "mess", "chow", "cook", "cooked"],
    "sleep":  ["slept", "sleeping", "bunk", "bunks", "bed", "beds", "rack", "racks", "berthing"],
    "slept":  ["sleep", "bunk", "bunks", "bed", "beds", "rack", "racks"],
    "work":   ["worked", "working", "duty", "watch", "operate", "operated", "station"],
    "live":   ["lived", "living", "berthing", "bunk", "quarters", "crew"],
    "shower": ["showers", "bath", "wash", "washing", "hygiene", "head"],
    "toilet": ["head", "restroom", "bathroom", "latrine"],
    "gun":    ["guns", "deck gun", "cannon", "weapon", "weapons", "armament", "5 inch", "4 inch", "gun action"],
    "shoot":  ["fire", "fired", "firing", "launch", "launched", "torpedo", "attack"],
    "dive":   ["dived", "diving", "submerge", "submerged", "submerging", "crash dive"],
    "speed":  ["knots", "fast", "faster", "slow", "slower", "velocity"],
    "fast":   ["speed", "knots", "faster", "velocity", "slow", "slower"],
    "faster": ["fast", "speed", "knots", "velocity"],
    "engine": ["engines", "motor", "motors", "diesel", "electric", "power", "drive"],
    # crew-size questions: "men" and "served" should find crew/complement content
    "men":    ["crew", "sailors", "crewmen", "enlisted", "personnel", "complement"],
    "served": ["crew", "crewmen", "complement", "enlisted", "assigned"],
    "crew":   ["men", "sailors", "crewmen", "complement", "personnel", "enlisted"],
    "crews":  ["crew", "men", "sailors", "crewmen", "complement", "personnel", "enlisted"],
    # medical
    "doctors": ["doctor", "medical", "pharmacist", "corpsman", "medic", "physician"],
    "doctor":  ["doctors", "medical", "pharmacist", "corpsman", "medic", "physician", "health", "sick", "ill", "medicine"],
    "medical": ["doctor", "doctors", "pharmacist", "corpsman", "medic", "hospital", "health", "sick", "ill", "medicine", "injury"],
    # supply / resupply
    "resupplied": ["resupply", "supply", "supplies", "fuel", "reloaded", "restock", "tender", "tenders"],
    "resupply":   ["resupplied", "supply", "supplies", "fuel", "restock", "tender", "tenders"],
    "tender":     ["tenders", "support ship", "resupply", "supply", "base", "flotilla", "fulton", "sperry", "depot"],
    "tenders":    ["tender", "support ship", "resupply", "supply", "base", "fulton", "sperry"],
    # radar (distinct from sonar — different technology)
    "radar":  ["sj", "sd", "surface search", "air search", "detection", "sensors", "electronic", "radio", "contact", "pip", "scan"],
    # decommission
    "decommissioned":   ["decommissioning", "decommission", "retired", "mothballed", "inactive"],
    "decommissioning":  ["decommissioned", "decommission", "retired", "mothballed"],
    # museum / preservation
    "preserved":  ["preservation", "restore", "restored", "maintain", "museum"],
    "museum":     ["preserved", "preservation", "historic", "landmark", "exhibit"],
    # war contribution / strategy
    "strategy":   ["strategic", "campaign", "plan", "mission", "objective", "tactics"],
    "contribute": ["contributed", "contribution", "role", "impact", "win", "winning"],
    "won":    ["win", "winning", "victory", "defeat", "outcome"],
    # illness / medical questions
    "sick":    ["ill", "illness", "health", "doctor", "pharmacist", "medical", "medicine", "injury", "injured", "wound", "wounded", "hurt"],
    "ill":     ["sick", "illness", "health", "doctor", "pharmacist", "medical"],
    "hurt":    ["injured", "injury", "wound", "wounded", "sick", "ill", "medical"],
    # computer / fire control questions → TDC in conning tower
    "computer":  ["torpedo data computer", "tdc", "fire control", "targeting", "conning tower", "periscope", "attack"],
    "computers": ["torpedo data computer", "tdc", "fire control", "targeting", "conning tower"],
    "tdc":       ["torpedo data computer", "computer", "fire control", "targeting", "attack"],
    # plural/singular bridging
    "rooms":  ["room"],
    "room":   ["rooms"],
    # sleeping / berthing — physical berthing terms only; do NOT include sleep/slept
    # which over-matches tour chunks about the sleeping *experience* (e.g. "I slept
    # in the aft torpedo room") when the visitor is asking about the physical bunks.
    "bunks":  ["bunk", "bed", "beds", "rack", "racks", "berthing"],
    "bunk":   ["bunks", "bunking", "bed", "beds", "rack", "racks", "berthing"],
    # "banks" is a common STT mishearing of "bunks" (also handled client-side)
    "banks":  ["bunks", "bunk", "bed", "beds", "rack", "racks", "berthing"],
    # crew quality / selection questions
    "smarter":  ["intelligent", "qualified", "trained", "selected", "better", "volunteers"],
    "sailors":  ["submariners", "crewmen", "crew", "enlisted", "men", "personnel"],
    "submariners": ["sailors", "crewmen", "crew", "enlisted", "men", "personnel"],
    # submerged / underwater propulsion vocabulary
    "underwater": ["submerged", "submerge", "dived", "diving", "dive", "battery", "batteries"],
    "submerged":  ["underwater", "dived", "diving", "dive", "battery", "batteries"],
    "needed":     ["need", "needs", "require", "required", "requires", "uses", "use"],
    "need":       ["needed", "needs", "require", "required", "requires"],
    # torpedo reload vocabulary
    "reloads":   ["reload", "reloading", "reloaded", "loading", "loaded", "skid", "skids"],
    "reload":    ["reloads", "reloading", "reloaded", "loading", "loaded", "skid", "skids", "tube", "tubes", "torpedo"],
    "reloading": ["reload", "reloads", "reloaded", "loading", "loaded", "skid", "skids"],
    "handled":   ["loaded", "done", "managed", "moved", "operated", "worked"],
    # food storage vocabulary
    "stored":    ["stowed", "stow", "storage", "kept", "loaded", "provisions", "provisioned"],
    "stowed":    ["stored", "storage", "stow", "kept", "provisions"],
    "kept":      ["stored", "stowed", "storage", "stow", "provisions"],
    "provisions":["food", "stores", "stored", "stowed", "supply", "supplies"],
    # torpedo singular/plural pairing
    "torpedo":   ["torpedoes", "fired", "launched", "shot", "warhead"],
    "torpedoes": ["torpedo", "fired", "launched", "shot", "warhead"],
    # underwater communication vocabulary — merged entry (see also batch-10 radio/telephone synonyms)
    "communication": ["communicate", "radio", "transmit", "message", "signal", "contact"],
    # Speech-to-text substitutions: common mis-transcriptions mapped to intended words
    # "controls" → "patrols" is a very common STT error (same syllable pattern)
    "controls":  ["patrols", "patrol", "war patrol", "missions", "mission", "voyages"],
    # "complete" / "completed" used when asking about patrols Pampanito finished
    "complete":  ["completed", "conducted", "finished", "ran", "made", "patrols"],
    # "afterdeck" (one word) ↔ "after deck" (two words) — both forms used by visitors
    "afterdeck": ["after deck", "deck", "gun", "deck gun", "aft", "after"],
    "foredeck":  ["forward deck", "deck", "gun", "deck gun", "forward"],
    # lifeguard mission / downed pilots rescue
    "lifeguard": ["rescue", "downed", "pilots", "airmen", "aviators"],
    "airmen":    ["lifeguard", "pilots", "aviators", "downed", "rescue"],
    "pilots":    ["airmen", "lifeguard", "aviators", "downed", "rescue", "aircraft"],
    "downed":    ["lifeguard", "airmen", "pilots", "aviators", "rescue"],
    # mine-laying
    "mines":       ["mine", "minelaying", "lay", "laying"],
    "mine":        ["mines", "minelaying", "lay", "laying"],
    "minelaying":  ["mines", "mine", "lay", "laying"],
    # wolfpack / coordinated attack
    "wolfpack":  ["wolf", "pack", "coordinated", "tactics", "packs"],
    "wolfpacks": ["wolfpack", "wolf", "pack", "coordinated", "tactics"],
    "wolf":      ["wolfpack", "wolfpacks", "pack", "coordinated"],
    # convoy / merchant shipping
    "convoy":   ["convoys", "merchant", "shipping", "transports", "fleet"],
    "convoys":  ["convoy", "merchant", "shipping", "transports", "fleet"],
    # aircraft threat
    "aircraft":  ["plane", "planes", "airplane", "airplanes", "patrol"],
    "airplane":  ["aircraft", "plane", "planes", "airplanes"],
    "planes":    ["aircraft", "airplane", "airplanes", "plane"],
    "plane":     ["aircraft", "airplane", "airplanes", "planes"],
    # seasickness
    "seasick":    ["seasickness", "sick", "nauseous", "motion", "vomit"],
    "seasickness":["seasick", "sick", "nauseous", "motion"],
    "nauseous":   ["seasick", "seasickness", "sick", "motion"],
    # claustrophobia
    "claustrophobia":  ["confined", "enclosed", "tight", "crowded", "phobia"],
    "claustrophobic":  ["claustrophobia", "confined", "enclosed", "tight"],
    "confined":        ["claustrophobia", "claustrophobic", "enclosed", "tight"],
    # warship / naval vessel types
    "warship":   ["warships", "destroyer", "cruiser", "naval", "vessel"],
    "warships":  ["warship", "destroyer", "cruiser", "naval", "vessels"],
    "destroyer": ["warship", "warships", "escort", "destroyer escort"],
    # galley / kitchen
    "galley":  ["kitchen", "cook", "cooks", "cooking", "chow", "mess"],
    "kitchen": ["galley", "cook", "cooks", "cooking", "chow", "food"],
    # snorkel (pam_175)
    "snorkel":  ["breathe", "air", "diesel", "mast", "snorkeling", "snort"],
    "snorkeling": ["snorkel", "snort", "diesel", "surface", "recharge"],
    "snort":    ["snorkel", "snorkeling", "diesel", "recharge"],
    # control room (pam_156)
    "christmas":  ["tree", "green board", "board", "dials", "diving", "control"],
    "green":      ["board", "christmas", "tree", "light", "dive", "safe"],
    # garbage / trash disposal (pam_158)
    "garbage":   ["trash", "waste", "disposal", "dispose", "gdu", "discard"],
    "trash":     ["garbage", "waste", "disposal", "dispose", "gdu"],
    "disposal":  ["garbage", "trash", "waste", "dispose", "gdu"],
    "dispose":   ["garbage", "trash", "waste", "disposal", "gdu"],
    # enemy survivors (pam_159)
    "survivors": ["survivor", "rescued", "rescue", "enemy", "prisoner"],
    "survivor":  ["survivors", "rescued", "rescue", "enemy", "prisoner"],
    # fires / flooding (pam_160)
    "fire":      ["fires", "flooding", "flood", "emergency", "emergency procedures", "danger"],
    "fires":     ["fire", "flooding", "flood", "emergency"],
    "flooding":  ["flood", "fire", "fires", "emergency", "leak", "leaking", "tube", "tubes", "outer", "door", "breech", "torpedo", "launch"],
    "flood":     ["flooding", "fire", "fires", "emergency", "leak", "ballast", "tank", "tanks", "dive", "submerge"],
    "emergency": ["fire", "fires", "flooding", "flood", "aground", "danger", "crash"],
    "leak":      ["flooding", "flood", "fire", "damage", "hull"],
    # periscope feather (pam_161)
    "feather":   ["periscope", "wake", "spray", "surface", "visible", "scope"],
    "wake":      ["feather", "periscope", "surface", "visible", "wave"],
    # boredom / morale (pam_162)
    "boredom":   ["boring", "morale", "entertainment", "recreation", "pass time"],
    "boring":    ["boredom", "morale", "entertainment", "recreation"],
    "morale":    ["boredom", "boring", "entertainment", "recreation", "crew"],
    "entertainment": ["boredom", "boring", "morale", "recreation", "games"],
    "recreation":    ["boredom", "boring", "morale", "entertainment", "games"],
    # grounded / aground (pam_164)
    "aground":   ["grounded", "ground", "shoal", "shallow", "stuck"],
    "grounded":  ["aground", "ground", "shoal", "shallow", "stuck"],
    # battle stars (pam_166)
    "stars":     ["battle", "star", "award", "awarded", "recognition", "credit"],
    "star":      ["battle", "stars", "award", "awarded"],
    # flying bridge (pam_167)
    "bridge":    ["flying", "conn", "surface", "watch", "lookout", "top"],
    "flying":    ["bridge", "conn", "top", "platform"],
    # deep / dive depth (pam_168)
    "deep":      ["depth", "feet", "test", "dive", "diving", "crush", "hull"],
    "depth":     ["deep", "feet", "test", "dive", "underwater", "running", "problem", "failure"],
    "feet":      ["deep", "depth", "test", "400", "300"],
    # magnetic exploder / dud torpedoes (pam_169)
    "magnetic":  ["exploder", "exploders", "dud", "duds", "torpedo", "fail"],
    "exploder":  ["magnetic", "exploders", "dud", "duds", "torpedo", "fail"],
    "exploders": ["magnetic", "exploder", "dud", "duds", "torpedo"],
    "dud":       ["duds", "magnetic", "exploder", "torpedo", "malfunction", "failed"],
    "duds":      ["dud", "magnetic", "exploder", "torpedo", "malfunction"],
    # celebrate / victory (pam_171)
    "celebrate": ["celebration", "celebrating", "victory", "attack", "successful", "after"],
    "celebration": ["celebrate", "celebrating", "victory", "attack"],
    "victory":   ["celebrate", "celebration", "successful", "won", "win", "vmail", "microfilm", "mail"],
    # return to port / liberty (pam_172)
    "liberty":   ["port", "leave", "rest", "r&r", "shore", "hawaii", "pearl"],
    "leave":     ["liberty", "port", "rest", "r&r", "shore"],
    "r&r":       ["liberty", "leave", "rest", "port"],
    "returned":  ["return", "port", "liberty", "leave", "patrol"],
    "return":    ["returned", "port", "liberty", "leave", "patrol"],
    # Silent Service / nickname (pam_173)
    "silent":    ["service", "nickname", "secretive", "secret", "quiet"],
    "nickname":  ["silent", "service", "called", "known as", "name"],
    # ace / best commander (pam_170)
    "ace":       ["best", "top", "successful", "commander", "captain", "score"],
    "best":      ["top", "ace", "successful", "most", "commander", "captain"],
    "top":       ["best", "ace", "successful", "most", "commander"],
    # periscope depth (pam_176)
    "periscope": ["scope", "lens", "look", "observation", "conning", "tower"],
    # construction / building (pam_174)
    "construction": ["build", "built", "building", "shipyard", "keel", "launch"],
    "shipyard":     ["build", "built", "construction", "built", "keel"],
    "keel":         ["shipyard", "construction", "built", "build", "launch"],
    # qualification / dolphins / insignia (pam_136, pam_137)
    "qualified":   ["qualification", "qualify", "dolphins", "pin", "insignia", "certified", "certification"],
    "qualify":     ["qualified", "qualification", "dolphins", "pin", "insignia"],
    "dolphins":    ["qualified", "qualification", "insignia", "pin", "badge", "warfare"],
    "insignia":    ["dolphins", "qualified", "pin", "badge", "warfare", "qualification"],
    "badge":       ["insignia", "dolphins", "pin", "qualified"],
    "certification": ["qualified", "qualify", "qualification", "insignia"],
    # executive officer / XO (pam_139)
    "executive":   ["xo", "exec", "officer", "second", "command"],
    "xo":          ["executive", "exec", "officer", "second", "command"],
    "exec":        ["executive", "xo", "officer", "second"],
    # battle stations / general quarters (pam_140)
    "battle":      ["stations", "general quarters", "gq", "combat", "quarters", "manned"],
    "stations":    ["battle", "station", "general quarters", "gq", "quarters"],
    "quarters":    ["battle stations", "general quarters", "station", "gq"],
    # pharmacist / corpsman — extend existing entries
    "pharmacist":  ["corpsman", "medic", "medical", "doctor", "mate", "surgeon"],
    "corpsman":    ["pharmacist", "medic", "medical", "doctor", "mate"],
    "mate":        ["pharmacist", "corpsman", "medic"],
    # ballast / buoyancy / diving (pam_143)
    "ballast":     ["tank", "tanks", "dive", "diving", "submerge", "flood", "blow", "buoyancy"],
    "buoyancy":    ["ballast", "tank", "tanks", "float", "dive", "submerge"],
    "blow":        ["ballast", "tank", "tanks", "surface", "surfaced"],
    # fleet boat / fleet submarine (pam_146)
    "fleet":       ["boat", "submarine", "class", "type", "design"],
    # patrol report / after-action (pam_144)
    "report":      ["reports", "patrol report", "log", "logs", "record", "records", "documented"],
    "reports":     ["report", "patrol report", "log", "logs", "record"],
    # Gato / Balao / class differences (pam_148)
    "gato":        ["balao", "class", "submarine", "design", "type"],
    "balao":       ["gato", "class", "submarine", "design", "type", "depth"],
    "class":       ["gato", "balao", "tench", "type", "design", "difference"],
    "difference":  ["class", "compare", "compared", "versus", "vs", "unlike", "control room", "conning", "tower"],
    "versus":      ["difference", "vs", "compare", "compared", "unlike", "control room", "conning", "tower"],
    "vs":          ["versus", "difference", "compare", "compared"],
    # died / killed (pam_154 / pam_056)
    "died":        ["killed", "death", "dead", "die", "lost", "casualties"],
    "die":         ["died", "killed", "death", "dead", "casualties"],
    "killed":      ["died", "death", "dead", "die", "lost", "casualties"],
    "death":       ["died", "killed", "dead", "die", "casualties"],
    # orders / patrol assignments (pam_155 / pam_096)
    # One-directional: "orders" finds pam_096 ("assignments"); but "assignments"
    # already finds pam_096 directly — don't let it also expand to "orders" (pam_155)
    "orders":      ["assignments", "assigned", "mission", "directed", "patrol"],
    "assigned":    ["orders", "mission", "directed"],
    # recharge / battery (pam_147)
    "recharge":    ["recharging", "recharged", "charge", "charging", "battery", "batteries"],
    "recharging":  ["recharge", "recharged", "charge", "charging", "battery", "batteries"],
    "batteries":   ["battery", "recharge", "recharging", "charge", "power", "electric"],
    "battery":     ["batteries", "recharge", "recharging", "charge", "power", "electric", "forward battery", "cells", "lead-acid"],
    # destroyer / tin can threat (pam_150)
    "destroyers":  ["destroyer", "escort", "escorts", "tin", "threat", "anti-submarine", "asw"],
    "tin":         ["destroyer", "destroyers", "can", "escort", "asw"],
    "escort":      ["destroyer", "destroyers", "escorts", "anti-submarine", "asw"],
    "escorts":     ["destroyer", "destroyers", "escort", "anti-submarine", "asw"],
    # daily / duties (pam_149)
    "daily":       ["duties", "day", "routine", "typical", "schedule", "work"],
    "duties":      ["daily", "job", "tasks", "role", "responsibility", "routine"],
    "routine":     ["daily", "duties", "day", "schedule", "typical"],
    # commissioning (pam_152)
    "commissioning": ["commissioned", "ceremony", "day", "placed", "service"],
    "commissioned":  ["commissioning", "ceremony", "day", "placed", "service"],
    # sound / noise (pam_151)
    "sound":   ["sounds", "hear", "heard", "noise", "loud", "bang", "explosion"],
    "sounds":  ["sound", "hear", "heard", "noise", "loud", "bang"],
    "hear":    ["sound", "sounds", "heard", "noise", "loud"],
    "heard":   ["sound", "sounds", "hear", "noise", "bang"],
    "noise":   ["sound", "sounds", "hear", "heard", "loud", "bang", "explosion"],
    "loud":    ["sound", "noise", "hear", "heard", "bang", "explosion"],
    "bang":    ["sound", "noise", "explosion", "heard", "loud"],
    # POW rescue vocabulary (pam_138)
    "rescue":  ["rescued", "rescuing", "save", "saved", "survivor", "survivors", "pow", "prisoner"],
    "rescued": ["rescue", "rescuing", "save", "saved", "survivor", "survivors", "pow"],
    "prisoner":["prisoners", "pow", "pows", "captive", "captives", "rescued", "rescue"],
    "prisoners":["prisoner", "pow", "pows", "captive", "captives", "rescued"],
    "pow":     ["prisoner", "prisoners", "captive", "captives", "rescued", "rescue"],
    "pows":    ["prisoner", "prisoners", "pow", "captive", "captives", "rescued"],
    # wear / clothing (pam_135)
    "wore":    ["wear", "wearing", "worn", "clothes", "clothing", "uniform", "uniforms"],
    "wear":    ["wore", "wearing", "worn", "clothes", "clothing", "uniform", "uniforms"],
    "wearing": ["wear", "wore", "worn", "clothes", "clothing", "uniform"],
    "clothes": ["clothing", "uniform", "uniforms", "wore", "wear", "wearing"],
    "clothing":["clothes", "uniform", "uniforms", "wore", "wear", "wearing", "dress"],
    "uniform": ["uniforms", "clothes", "clothing", "wore", "wear", "dress"],
    "uniforms":["uniform", "clothes", "clothing", "wore", "wear", "dress"],
    # OOD / officer of the deck (pam_177)
    "ood":       ["deck", "deck watch", "officer", "watch", "conn", "conning", "underway"],
    "conn":      ["ood", "deck", "officer", "watch", "conning", "bridge"],
    # conning tower (pam_178)
    "conning":   ["tower", "conn", "periscope", "helm", "tdc", "fairwater", "attack"],
    "tower":     ["conning", "conn", "fairwater", "periscope", "tdc", "helm"],
    "fairwater": ["conning", "tower", "sail", "conn"],
    # training / qualification (pam_179)
    "training":  ["trained", "train", "school", "submarine school", "new london", "qualification", "qualify"],
    "trained":   ["training", "train", "school", "submarine school", "new london"],
    "school":    ["submarine school", "qualify", "qualification"],
    # sound-powered telephone (pam_180)
    "telephone": ["phone", "phones", "sound-powered", "spt", "circuit", "intercom"],
    "phone":     ["telephone", "phones", "sound-powered", "spt", "circuit", "intercom"],
    "intercom":  ["telephone", "phone", "sound-powered", "spt", "circuit"],
    # communicate / recognize (pam_180, pam_181)
    "recognize":  ["recognition", "silhouette", "night", "identification", "identify", "dark"],
    # night identification / silhouette recognition (pam_181)
    "identify":  ["recognition", "silhouette", "night", "identify", "identification", "oni", "dark"],
    "silhouette":["identify", "recognition", "night", "identification", "oni", "dark"],
    "recognition":["identify", "identification", "silhouette", "night", "dark"],
    # after torpedo room / aft (pam_182)
    "stern":     ["aft", "after", "rear", "torpedo room", "tubes"],
    # volunteer / selection (pam_183)
    "volunteer": ["volunteers", "volunteered", "selected", "selection", "screened", "choose"],
    "volunteers":["volunteer", "volunteered", "selected", "selection", "screened"],
    "screened":  ["volunteer", "selected", "selection", "screen", "testing", "physical"],
    "selection": ["volunteer", "volunteers", "selected", "screened", "choose", "pick"],
    # sunk / survive.  The sink family once also expanded to lost, survival,
    # survive and casualty, written for pam_184 (surviving one's own boat being
    # sunk).  pam_ was removed on 17 September 2026, and the expansion then
    # pulled survivor and loss records into "what ships did Pampanito sink"
    # (5 October 2026).  It now means sinking ships, and includes "sank", the
    # word the records use.
    "sunk":      ["sink", "sinking", "sank"],
    "sink":      ["sunk", "sinking", "sank"],
    "sinking":   ["sunk", "sink", "sank"],
    "survival":  ["sunk", "sink", "survive", "casualty", "casualties", "escape"],
    "survive":   ["sunk", "sink", "sinking", "survival", "casualty", "casualties"],
    # night surface attack / deck gun (pam_185, pam_222)
    "surface":   ["surfaced", "surfacing", "awash", "deck", "gun", "guns", "deck gun", "attack", "target"],
    "surfaced":  ["surface", "surfacing", "awash"],
    "surfacing": ["surface", "surfaced", "blow", "awash"],
    # lookout / binoculars / aircraft (pam_186)
    "lookout":   ["lookouts", "watch", "binoculars", "bridge watch", "aircraft", "sector"],
    "lookouts":  ["lookout", "watch", "binoculars", "bridge watch", "aircraft"],
    "binoculars":["lookout", "lookouts", "watch", "glasses", "optics"],
    # refueled / fuel (pam_187)
    "refueled":  ["fuel", "fueled", "refuel", "refueling", "tender", "base", "guam", "midway"],
    "refuel":    ["refueled", "fuel", "fueled", "refueling", "tender", "base"],
    "refueling": ["refueled", "fuel", "fueled", "refuel", "tender", "base"],
    # angle on the bow / AOB (pam_188)
    "aob":       ["angle", "bow", "target angle", "approach angle", "track"],
    "approach":  ["aob", "angle", "bow", "attack", "intercept", "course"],
    # radio / Pearl Harbor (pam_189)
    "radio":     ["communicate", "communication", "broadcast", "transmit", "ultra", "pearl harbor"],
    "communicate":["telephone", "phone", "sound-powered", "radio", "broadcast", "transmit", "communication", "transmission", "message", "signal", "contact", "talk"],
    "broadcast": ["radio", "communicate", "communication", "transmit", "pearl harbor"],
    "transmit":  ["radio", "broadcast", "communicate", "transmission", "signal"],
    "ultra":     ["radio", "intelligence", "decrypt", "signal", "code", "codebreaking", "jn25", "convoy", "route"],
    "contact":   ["radio", "communicate", "broadcast", "transmit", "pearl harbor", "signal", "magnetic", "exploder", "mark 6", "fuze", "fuse", "dud", "detonate"],
    # forward engine room (pam_190)
    "forward":   ["engine room", "fairbanks", "diesel", "forward engine", "engines"],
    "fairbanks": ["engine", "engines", "diesel", "forward engine room", "forward"],
    # celestial navigation / dead reckoning (pam_191)
    "celestial": ["sextant", "stars", "star sights", "navigation", "navigate", "dead reckoning"],
    "sextant":   ["celestial", "stars", "star sights", "navigation", "navigate"],
    "reckoning": ["dead reckoning", "celestial", "navigation", "navigate", "position"],
    "position":  ["celestial", "sextant", "navigate", "navigation", "fix", "dead reckoning"],
    # when to surface / surfacing timing (pam_192)
    "dusk":      ["surface", "surfaced", "surfacing", "sunset", "dark", "timing"],
    "timing":    ["surface", "surfaced", "when", "decision", "dusk", "sunset"],
    # escape trunk / Momsen lung (pam_193)
    "escape":    ["trunk", "hatch", "momsen", "lung", "abandon", "emergency"],
    "trunk":     ["escape", "hatch", "momsen", "lung", "abandon", "emergency"],
    "hatch":     ["escape", "trunk", "momsen", "lung", "abandon"],
    "momsen":    ["escape", "trunk", "hatch", "lung", "rescue"],
    # sonar / passive listening (pam_194)
    "sonar":     ["hydrophone", "passive", "listening", "doppler", "sound", "propeller", "screw"],
    "hydrophone":["sonar", "passive", "listening", "sound", "propeller"],
    "passive":   ["sonar", "hydrophone", "listening", "doppler", "active"],
    "doppler":   ["sonar", "hydrophone", "passive", "listening", "speed", "frequency"],
    # chief of the boat / COB (pam_195)
    "cob":       ["chief", "boat", "senior enlisted", "chief of the boat", "master chief"],
    # torpedo spread / fan shot (pam_196)
    "spread":    ["fan", "fan shot", "torpedo spread", "gyro", "salvo", "pattern", "spreads"],
    "spreads":   ["fan", "fan shot", "torpedo spread", "gyro", "salvo", "spread"],
    "fan":       ["spread", "spreads", "fan shot", "torpedo spread", "gyro", "salvo"],
    "salvo":     ["spread", "spreads", "fan", "torpedo", "multiple", "volley"],
    # collision / fratricide / deconflict (pam_197)
    "collision": ["collide", "colliding", "friendly fire", "fratricide", "deconflict", "sector"],
    "collide":   ["collision", "colliding", "friendly fire", "fratricide"],
    "colliding": ["collision", "collide", "friendly fire", "fratricide"],
    "fratricide":["collision", "collide", "friendly fire", "deconflict", "wolfpack"],
    "deconflict":["collision", "collide", "fratricide", "sector", "zone"],
    "friendly":  ["fratricide", "deconflict", "collision", "wolfpack", "zone", "sector"],
    "attacking": ["collision", "fratricide", "friendly fire", "collide"],
    # sonar / listen / operators (pam_194)
    "listen":    ["sonar", "hydrophone", "passive", "listening", "sound operators", "operators"],
    "listening": ["listen", "sonar", "hydrophone", "passive", "sound operators"],
    "operators": ["sonar", "hydrophone", "listen", "listening", "passive", "sound operators"],
    # targeting / fire control / AOB (pam_188)
    "targeting": ["aob", "angle", "bow", "fire control", "solution", "target"],
    "target":    ["targets", "targeting", "aob", "angle", "bow", "fire control", "solution"],
    "angle":     ["aob", "bow", "approach", "bearing", "target angle"],
    # periscope attack procedure (pam_198)
    "procedure": ["periscope", "attack", "approach", "step", "steps", "solution", "fire"],
    "step":      ["procedure", "steps", "periscope", "attack", "approach"],
    "steps":     ["procedure", "step", "periscope", "attack", "approach"],
    "firing":    ["fire", "fire solution", "tdc", "shoot", "attack", "torpedo"],
    "solution":  ["fire", "tdc", "firing", "bearing", "attack", "approach"],
    # after engine room (pam_199) — extends existing "forward" / "fairbanks" entries
    "aft":       ["after", "stern", "rear", "engine room", "maneuvering"],
    "rear":      ["aft", "after", "stern", "engine room"],
    # diving planes (pam_200)
    "planesman": ["planes", "bow planes", "stern planes", "depth", "hydroplane", "control"],
    "hydroplane":["planes", "bow planes", "planesman", "depth", "diving"],
    "bow":       ["planes", "planesman", "hydroplane", "bow planes", "forward"],
    "rudder":    ["planes", "planesman", "hydroplane", "stern planes", "yaw", "heading"],
    # radar (pam_201) — extends existing "aircraft" entries
    "sj":        ["radar", "surface search", "contact", "range", "bearing"],
    "sd":        ["radar", "air search", "aircraft", "plane", "warning"],
    # tropical heat / temperature (pam_202)
    "heat":      ["hot", "temperature", "tropical", "tropics", "sweat", "humid"],
    "hot":       ["heat", "temperature", "tropical", "tropics", "sweat", "humid"],
    "temperature":["heat", "hot", "tropical", "tropics", "celsius", "degrees"],
    "tropical":  ["heat", "hot", "temperature", "tropics", "pacific", "equator"],
    "tropics":   ["tropical", "heat", "hot", "temperature", "pacific", "equator"],
    "humid":     ["heat", "hot", "tropical", "sweat", "temperature"],
    # Visitor questions the 7.0 floor refused on 6 October although the record
    # answers them: faq_1114 says the tanks were "emptied overboard", faq_1171
    # names the "dehumidifier", faq_1301 gives test "depth".  Each entry is as
    # narrow as its question allows: broad expansions are how the old "sink"
    # rule went stale.  Wider forms were measured and changed nothing.
    "humidity":  ["humid", "dehumidifier", "moisture"],
    "dump":      ["emptied", "overboard"],
    "diving":    ["depth"],
    # submarine captain qualities (pam_203) — extends existing "ace/best" entries
    "captain":   ["commander", "co", "qualities", "leadership", "commanding", "officer", "skipper"],
    "commander": ["captain", "co", "qualities", "leadership", "commanding", "officer", "skipper"],
    # Navy words a visitor uses for what the records call something else
    # (6 October 2026).  "skipper" is in six records but not "Who commanded
    # USS Cod?"; no record says "bathroom" or "bends".
    "skipper":   ["captain", "commander", "commanding", "commanded"],
    "bathroom":  ["head", "heads", "toilet", "toilets"],
    "bathrooms": ["head", "heads", "toilet", "toilets"],
    "restroom":  ["head", "heads", "toilet", "toilets"],
    "bends":     ["decompression", "decompress"],
    "commanding":["captain", "commander", "co", "officer", "leadership"],
    "qualities": ["captain", "commander", "co", "leadership", "good", "best", "ace"],
    "leadership":["qualities", "captain", "commander", "co", "best", "ace"],
    # depth charge attack experience (pam_204) — extends existing "sonar/sound" entries
    "pinging":   ["sonar", "asdic", "hydrophone", "depth charge", "ping", "hunter"],
    "ping":      ["pinging", "sonar", "asdic", "hydrophone", "depth charge"],
    "asdic":     ["sonar", "pinging", "ping", "hydrophone", "depth charge", "jap"],
    "concussion":["depth charge", "explosion", "bang", "blast", "charge", "attack"],
    "scared":    ["depth charge", "fear", "terrifying", "terrified", "attack", "morale"],
    "fear":      ["depth charge", "scared", "terrifying", "morale", "attack"],
    "terrifying":["depth charge", "scared", "fear", "concussion", "attack"],
    # evading destroyers (pam_205) — extends existing "destroyer/silent" entries
    "evade":     ["evading", "evasion", "escape", "hide", "silent", "deep", "quiet"],
    "evading":   ["evade", "evasion", "escape", "hide", "silent", "deep", "quiet"],
    "evasion":   ["evade", "evading", "escape", "hide", "silent", "deep", "quiet"],
    "quiet":     ["silent", "silent running", "evade", "evasion", "noise"],
    "hide":      ["evade", "evading", "evasion", "silent", "deep", "quiet"],
    # aircraft threat (pam_206) — strengthens existing "aircraft/planes" entries
    "air":       ["aircraft", "airplane", "planes", "threat", "patrol", "bomb"],
    "bomb":      ["aircraft", "airplane", "depth charge", "attack", "threat"],
    "threat":    ["aircraft", "airplane", "destroyer", "destroyers", "danger"],
    # US Navy wolfpack tactics (pam_207) — strengthens existing "wolfpack" entries
    "coordinated":["wolfpack", "wolfpacks", "tactics", "pack", "group", "coordinate"],
    "coordinate": ["wolfpack", "wolfpacks", "tactics", "pack", "group", "coordinated"],
    "group":      ["wolfpack", "coordinated", "tactics", "pack", "coordinate"],
    # US subs vs enemy submarines (pam_208)
    "enemy":      ["japanese", "submarine", "enemy submarine", "batfish", "sank"],
    "batfish":    ["enemy submarine", "japanese submarine", "sank", "killed", "sink"],
    "engagements":["enemy submarine", "submarine", "batfish", "sank", "fight"],
    "engagement": ["enemy submarine", "submarine", "batfish", "sank", "fight"],
    "sank":       ["sunk", "sink", "sinking"],
    # magnetic vs contact exploder distinction (pam_209) — extends existing "magnetic/exploder" entries
    "mark":       ["mark 6", "magnetic", "exploder", "torpedo", "mark 14", "mark 18"],
    "detonate":   ["magnetic", "exploder", "contact", "dud", "fuze", "fuse", "fire"],
    "fuse":       ["magnetic", "exploder", "contact", "detonate", "fuze", "mark 6"],
    "fuze":       ["fuse", "magnetic", "exploder", "contact", "detonate", "mark 6"],
    # Japanese anti-submarine warfare (pam_210)
    "japanese":   ["asw", "anti-submarine", "japanese asw", "destroyer", "convoy", "depth charge"],
    "asw":        ["japanese", "anti-submarine", "destroyer", "destroyers", "depth charge"],
    "anti-submarine": ["asw", "japanese", "depth charge", "convoy", "destroyer"],
    "effectiveness":  ["japanese", "asw", "anti-submarine", "losses", "successful", "effective"],
    "effective":      ["effectiveness", "japanese", "asw", "anti-submarine", "losses"],
    "hunter":     ["asw", "anti-submarine", "japanese", "destroyer", "depth charge"],
    # submarine tender (pam_211)
    "fulton":     ["tender", "tenders", "support ship", "depot"],
    "depot":      ["tender", "tenders", "base", "support", "supply"],
    # Mark 14 depth-running problem (pam_212) — extends existing "torpedo/mark" entries
    "deeper":     ["depth", "running depth", "running", "mark 14", "dud", "exploder", "set", "failure", "torpedo"],
    "running":    ["run", "depth", "deeper", "failure", "torpedo", "problem", "running depth", "mark 14", "dud", "running deeper"],
    "buford":     ["mark 14", "torpedo", "depth", "running"],  # Lockwood slang
    "lockwood":   ["mark 14", "depth", "torpedo", "admiral"],
    # ULTRA intelligence (pam_213)
    "codebreaking":["ultra", "intelligence", "decrypt", "jn25", "convoy"],
    "decrypt":    ["ultra", "codebreaking", "intelligence", "code", "cipher"],
    "cipher":     ["ultra", "codebreaking", "decrypt", "code", "intelligence", "jn25"],
    "intelligence":["ultra", "codebreaking", "decrypt", "convoy", "route", "intercept"],
    "intercept":  ["ultra", "intelligence", "route", "convoy", "decrypt"],
    "frupac":     ["ultra", "intelligence", "codebreaking", "pearl harbor"],
    # down-the-throat shots (pam_214)
    "throat":     ["down-the-throat", "shot", "destroyer", "attack", "dealey", "bow-on"],
    "bow-on":     ["throat", "down-the-throat", "destroyer", "attack"],
    "desperate":  ["throat", "last resort", "attack", "destroyer", "counterattack"],
    "dealey":     ["harder", "destroyer", "throat", "medal", "honor", "attack"],
    "harder":     ["dealey", "destroyer", "throat", "medal", "honor"],
    # mine threat / avoidance (pam_215) — extends existing "mines" entries
    "minefields": ["mines", "mine", "threat", "avoid", "sweep", "shallow"],
    "minefield":  ["mines", "mine", "threat", "avoid", "sweep", "shallow"],
    "avoid":      ["mine", "mines", "minefields", "minefield", "evade", "evasion", "sweep", "threat", "cope"],
    "swept":      ["mines", "minefields", "minefield", "channel", "safe"],
    "shallow":    ["mines", "minefields", "minefield", "water", "reef"],
    # JANAC / tonnage accuracy (pam_216)
    "janac":      ["tonnage", "sinking", "claims", "accuracy", "accurate", "overclaim"],
    "tonnage":    ["janac", "sinking", "claims", "tons", "shipped", "merchant"],
    "overclaim":  ["janac", "tonnage", "claims", "accuracy", "overstated"],
    "overstated": ["janac", "tonnage", "claims", "accuracy", "overclaim"],
    "accurate":   ["janac", "tonnage", "claims", "accuracy", "overclaim", "confirmed"],
    "claims":     ["janac", "tonnage", "accurate", "accuracy", "sinking"],
    # strategic results / campaign impact (pam_217)
    "strategic":  ["campaign", "results", "impact", "oil", "shipping", "japan", "merchant"],
    "campaign":   ["strategic", "results", "impact", "war", "shipping", "pacific", "submarine", "tender", "supply", "base"],
    "impact":     ["strategic", "campaign", "results", "war", "shipping", "japan"],
    "decisive":   ["strategic", "campaign", "impact", "results", "merchant", "oil"],
    "merchant":   ["convoy", "convoys", "shipping", "tonnage", "tanker", "freighter"],
    "maritime":   ["merchant", "shipping", "tonnage", "convoy", "tanker"],
    "oil":        ["tanker", "fuel", "petroleum", "strategic", "crude", "dutch"],
    "tanker":     ["oil", "fuel", "petroleum", "merchant", "convoy", "tonnage"],
    # torpedo tube mechanics (pam_218)
    "tube":       ["torpedo tube", "breech", "outer door", "impulse", "flood", "fire"],
    "tubes":      ["torpedo tubes", "breech", "outer door", "impulse", "flood", "fire"],
    "breech":     ["tube", "tubes", "door", "torpedo", "loading", "seal"],
    "impulse":    ["tube", "tubes", "air", "launch", "fire", "torpedo"],
    "launch":     ["fire", "launch", "torpedo", "tube", "impulse", "eject"],
    "eject":      ["launch", "fire", "impulse", "torpedo", "tube"],
    "fired":      ["launch", "launched", "fire", "shoot", "shot", "torpedo", "tube"],
    # forward battery compartment / officers country (pam_219)
    "wardroom":   ["officers", "forward battery", "compartment", "meals", "captain", "xo"],
    "country":    ["officers", "wardroom", "forward battery", "quarters", "cabin"],
    "cabin":      ["wardroom", "officers", "captain", "co", "forward battery"],
    "stateroom":  ["cabin", "wardroom", "officers", "quarters", "forward battery"],
    "cells":      ["battery", "forward battery", "lead-acid", "power", "electric"],
    # Medal of Honor (pam_220)
    "medal":      ["honor", "moh", "gilmore", "cromwell", "fluckey", "o'kane", "award"],
    "honor":      ["medal", "moh", "award", "gilmore", "cromwell", "fluckey"],
    "moh":        ["medal", "honor", "award", "gilmore", "cromwell", "o'kane"],
    "gilmore":    ["medal", "honor", "growler", "take her down", "bridge"],
    "cromwell":   ["medal", "honor", "sculpin", "ultra", "sacrifice", "down"],
    "fluckey":    ["medal", "honor", "barb", "captain", "ace"],
    "gilmour":    ["gilmore", "medal", "honor"],  # STT misspelling
    # submarine mail (pam_221)
    "mail":       ["letters", "post", "postal", "vmail", "home", "family"],
    "letters":    ["mail", "post", "postal", "vmail", "home", "family", "write"],
    "vmail":      ["mail", "letters", "postal", "microfilm", "victory", "censored", "microfilmed", "fpo", "censor", "blacked", "fremantle"],
    "postal":     ["mail", "letters", "vmail", "fpo", "post office"],
    "censor":     ["mail", "letters", "censored", "post", "patrol"],
    "microfilm":  ["vmail", "victory", "mail", "letters", "censored"],
    # deck guns vs torpedoes (pam_222) — extends existing "gun" entries
    "guns":       ["gun", "deck gun", "5 inch", "4 inch", "surface", "gun action"],
    "gun action": ["guns", "gun", "deck gun", "surface attack", "5 inch", "gun fight"],
    "conserve":   ["torpedoes", "torpedo", "guns", "gun", "save", "deck gun", "instead", "rather"],
    "sampan":     ["guns", "gun", "deck gun", "small", "vessel", "target"],
    # conning tower vs control room (pam_223)
    "compared":   ["versus", "difference", "control room", "conning", "tower"],
    # Presidential Unit Citation (pam_224)
    "presidential":["citation", "puc", "unit", "award", "honor", "pampanito"],
    "citation":    ["presidential", "puc", "unit", "award", "honor"],
    "puc":         ["presidential", "citation", "unit", "award", "honor"],
    "unit":        ["presidential", "citation", "puc", "award"],
    # two periscopes (pam_225)
    "periscopes":  ["periscope", "attack scope", "search scope", "two", "scopes"],
    "scopes":      ["periscope", "periscopes", "attack scope", "search scope", "two"],
    "scope":       ["periscope", "periscopes", "attack scope", "search scope"],
    "attack scope":["periscope", "periscopes", "search scope", "thin", "feather"],
    "search scope":["periscope", "periscopes", "attack scope", "large", "magnification"],
    # Pampanito's war record / ships sunk (pam_226)
    # NOTE: "pampanito" itself is deliberately NOT expanded.  Nearly every
    # visitor question names the boat they are standing on, so mapping it to
    # war-record vocabulary injected "sank / patrols / war record" into
    # unrelated questions — "when was the Pampanito built" retrieved the
    # ships-sunk narration instead of the build date.  The reverse mappings
    # below still route genuine war-record questions to the right chunks.
    "record":      ["pampanito", "sank", "sunk", "ships", "patrols", "war record"],
    "patrols":     ["war patrol", "patrol", "pampanito", "record", "six", "missions"],
    # ----------  batch 12 follow-up synonym fixes  ----------
    # depth-running problem (pam_212)
    "problem":    ["failure", "torpedo", "malfunction", "dud", "depth", "running"],
    # mine threat / avoidance (pam_215)
    "avoiding":   ["mine", "mines", "minefield", "evasion", "evade", "avoid"],
    "avoidance":  ["mine", "mines", "minefield", "evasion", "evade", "avoid"],
    # Medal of Honor (pam_220)
    "decorated":  ["medal", "honor", "moh", "award", "gilmore", "fluckey", "citation"],
    # submarine mail (pam_221)
    "families":   ["family", "mail", "letters", "home", "loved"],
    "family":     ["families", "mail", "letters", "home", "loved"],
    "delivered":  ["mail", "letters", "post", "postal", "deliver"],
    "deliver":    ["mail", "letters", "post", "postal", "delivered"],
    # deck guns vs torpedoes (pam_222)
    "rather":     ["instead", "versus", "gun", "guns", "deck gun", "conserve"],
    "instead":    ["rather", "versus", "gun", "guns", "deck gun", "conserve"],
    # attack/search periscope (pam_225)
    "two":        ["periscopes", "attack scope", "search scope", "scopes"],
    # Mark 14 depth running failure (pam_212)
    "failure":    ["failed", "depth", "running", "problem", "mark 14", "dud", "torpedo"],
    "failed":     ["failure", "depth", "running", "problem", "dud", "torpedo"],
    # ULTRA / convoy routes (pam_213)
    "decoded":    ["ultra", "codebreaking", "cipher", "jn25", "decrypt"],
    "jn25":       ["ultra", "cipher", "codebreaking", "decrypt", "code", "intelligence"],
    # loading into tube (pam_218)
    "loaded":     ["load", "torpedo", "tube", "tubes", "breech", "skid", "reload"],
    "loading":    ["load", "torpedo", "tube", "tubes", "breech", "skid", "reload"],
    "sequence":   ["tube", "tubes", "torpedo", "firing", "flood", "breech", "outer", "launch", "steps"],
    # V-mail (pam_221) — note: "v-mail" tokenizes to "vmail"; key handles both
    "write":      ["mail", "letters", "vmail", "family", "home"],
    "wrote":      ["mail", "letters", "vmail", "family", "home"],
    # submarine tender services (pam_211)
    "services":   ["tender", "tenders", "support", "supply", "repair", "resupply"],
    "provided":   ["tender", "tenders", "supply", "support", "repair", "resupply"],
    "provides":   ["tender", "tenders", "supply", "support", "repair", "resupply"],
}


# Compound terms whose meaning is unrelated to the words they are built from.
# When the query contains one, the listed constituent is kept but NOT expanded:
# "depth" normally maps to deep/feet/dive/underwater, which turns "what is a
# depth charge" into a query about diving depth and buries the depth-charge
# entry entirely.  Tokenisation is word-at-a-time, so these are matched as
# adjacent token pairs rather than as multi-word synonym keys (which can never
# fire — see the dead "war record" / "attack scope" keys in QUERY_SYNONYMS).
COMPOUND_GUARDS: Dict[tuple[str, str], set[str]] = {
    ("depth", "charge"): {"depth"},
    ("depth", "charges"): {"depth"},
    ("depth", "charging"): {"depth"},
}


def expand_query_tokens(tokens: List[str]) -> List[str]:
    """Return query tokens plus corpus-side synonyms for better vocabulary coverage."""
    suppress: set[str] = set()
    for first, second in zip(tokens, tokens[1:]):
        guarded = COMPOUND_GUARDS.get((first, second))
        if guarded:
            suppress |= guarded

    expanded = list(tokens)
    seen = set(tokens)
    for t in tokens:
        if t in suppress:
            continue
        for syn in QUERY_SYNONYMS.get(t, []):
            if syn not in seen:
                expanded.append(syn)
                seen.add(syn)
    return expanded


# Multiplier applied when a question matches a FAQ title verbatim.  Raised from
# a hardcoded 8.0 when scoring moved to BM25: the score scale changed, and at
# 8.0 an exact title match no longer outranked chunks that merely shared more
# synonym-expanded tokens ("Where is the Pampanito?" returned her war record).
EXACT_TITLE_BOOST = float(os.getenv("EXACT_TITLE_BOOST", "20.0"))

# BM25 length-normalisation parameters.  k1 controls how quickly additional
# term matches stop adding score; b controls how strongly length is penalised
# (0 = ignore length, 1 = fully normalise).
#
# b is well below the usual 0.75 default because chunk length here reflects
# *kind*, not verbosity: a 12-token line of tour narration and an 89-token FAQ
# answer are different sorts of content, not a terse and a padded version of
# the same thing.  Penalising length hard let short narration fragments outrank
# the FAQ entry that directly answered the question — "what is a depth charge"
# returned a remark about atheists in foxholes ahead of the depth-charge entry.
BM25_K1 = 1.5
BM25_B = float(os.getenv("BM25_B", "0.3"))

_avg_chunk_tokens: Optional[float] = None
_doc_freq: Optional[Dict[str, int]] = None
_doc_count: int = 0


def _corpus_stats() -> tuple[float, Dict[str, int], int]:
    """Mean chunk length and per-token document frequency, computed once.

    Both are needed for BM25 and both depend on every corpus being loaded, so
    they are built lazily on first retrieval rather than at import time.
    """
    global _avg_chunk_tokens, _doc_freq, _doc_count
    if _avg_chunk_tokens is None:
        counts: List[int] = []
        freq: Dict[str, int] = {}
        # FLEETSUB_MANUAL is deliberately excluded.  It is ~2,200 long chunks
        # of 1946 engineering prose against ~760 of museum narration, so
        # folding it in shifts both the average chunk length and the document
        # frequency of common terms enough to change answers that have nothing
        # to do with it — measured, it cost a point of self-retrieval and one
        # of three off-script questions even with the manual's own retrieval
        # weight set to zero.  Statistics stay anchored to the museum corpora;
        # the manual is scored against them as a supplementary index.
        for corpus in (FAQ, SHORTS):
            for ch in corpus:
                toks = set(tokenize(ch.get("text", "") or ""))
                if not toks:
                    continue
                counts.append(len(toks))
                for tok in toks:
                    freq[tok] = freq.get(tok, 0) + 1
        _avg_chunk_tokens = (sum(counts) / len(counts)) if counts else 1.0
        _doc_freq = freq
        _doc_count = len(counts)
    return _avg_chunk_tokens, _doc_freq or {}, _doc_count


def _idf(token: str) -> float:
    """Inverse document frequency: rare terms discriminate, common ones don't.

    Without this every matched term counts the same, so "how did the
    ventilation work" scores a chunk containing only the synonym-expanded
    "watch" as highly as one that actually discusses ventilation.
    """
    _, freq, total = _corpus_stats()
    n = freq.get(token, 0)
    return math.log(1 + (total - n + 0.5) / (n + 0.5))


def overlap_score(query_tokens: List[str], text: str) -> float:
    """Length-normalised token overlap between a synonym-expanded query and text.

    A raw match count rewards long chunks purely for having a large vocabulary:
    a 24,000-character FAQ entry intersects almost any query and so won every
    question that didn't match a FAQ title outright, answering "how did the air
    system work" from an entry about depth-charge attacks.

    BM25 saturation fixes that.  Additional matched terms give diminishing
    returns (k1), and the score is divided by chunk length relative to the
    corpus average (b), so a long chunk must match proportionally more of the
    query to outrank a short, precise one.
    """
    expanded = expand_query_tokens(query_tokens)
    text_tokens = set(tokenize(text))
    matched = set(expanded) & text_tokens
    if not matched:
        return 0.0
    avg_len, _, _ = _corpus_stats()
    length_ratio = len(text_tokens) / avg_len
    # Binary term frequency (presence, not count), so the saturation term is
    # the same for every matched token and only the IDF weighting varies.
    saturation = (BM25_K1 + 1) / (1 + BM25_K1 * (1 - BM25_B + BM25_B * length_ratio))
    return sum(_idf(tok) for tok in matched) * saturation


def detect_intent(query_tokens: List[str], raw_question: str = "") -> Dict[str, Any]:
    """
    Very lightweight intent detection used only to gate obviously-wrong hits.
    """
    tset = set(query_tokens)
    raw_lower = raw_question.lower()
    # True only when the query explicitly asks about BOTH Mark 14 and Mark 18,
    # or uses comparison language alongside a specific Mark reference.
    # Earlier broad condition ("torpedo" + "mark") triggered for any single-Mark
    # torpedo question (e.g. "why did the Mark 14 fail?") which boosted the
    # encyclopedia faq_982 entry far above the specific repair/failure FAQs.
    _compare_words = {"vs", "versus", "difference", "differences", "compare",
                      "comparison", "better", "worse", "prefer", "preferred",
                      "advantage", "advantages", "disadvantage", "disadvantages"}
    wants_mark_compare = bool(
        ("14" in tset and "18" in tset) or
        (("14" in tset or "18" in tset) and ("mark" in tset) and (tset & _compare_words)) or
        re.search(r"mark\s*14.{0,20}mark\s*18|mark\s*18.{0,20}mark\s*14", raw_lower)
    )

    # Quantity question: "how many", "how much", "what number", etc.
    wants_quantity = bool(
        re.search(r"how many|how much|how\s+\w+\s+(are|were|is|was)\b", raw_lower) or
        "many" in tset or "count" in tset or "number of" in raw_lower
    )

    # Location question: starts with "where" or contains key where-phrases
    is_where_question = bool(
        re.match(r"\s*where\b", raw_lower) or
        re.search(r"\bwhere (did|do|does|is|are|was|were|can)\b", raw_lower)
    )

    # Causal/reason question: starts with "why" or asks for a reason/cause
    is_why_question = bool(
        re.match(r"\s*why\b", raw_lower) or
        re.search(r"\b(reason|reasons|cause|causes|caused|motive|motives|motivation)\b", raw_lower)
    )

    return {
        "wants_mark_compare": wants_mark_compare,
        "wants_quantity": wants_quantity,
        "is_where_question": is_where_question,
        "is_why_question": is_why_question,
    }


MARK_COMPARE_SIGNAL_TERMS = [
    "mark 14", "mk 14", "mark 18", "mk 18",
    "steam", "wet heater", "wet-heater",
    "electric", "battery",
    "torpex", "warhead", "range", "speed"
]

# Phrases that indicate a chunk is *comparing* rather than just enumerating.
COMPARISON_LANGUAGE = [
    "advantage", "advantages", "on the other hand", "better",
    "however", "compare", "comparison", "differ", "whereas",
    "versus", "vs.", "trade-off", "tradeoff",
]


def intent_gate(text: str, intent: Dict[str, Any]) -> bool:
    """
    If the question is clearly about Mk14 vs Mk18, require signal terms.
    Otherwise allow.
    """
    if not intent.get("wants_mark_compare"):
        return True

    tl = (text or "").lower()
    return any(k in tl for k in MARK_COMPARE_SIGNAL_TERMS)


# (score, chunk, source_id)
Hit = Tuple[float, Dict[str, Any], str]


MUSEUM_BOOST = float(os.getenv("MUSEUM_BOOST", "2.0"))
# A question that names a boat (by name, or by hull number written with "SS")
# ranks that boat's own records above general ones.  Without it "what ships
# did the Pampanito sink" was answered by a short record about Japanese
# submarines that shared "ships" and synonyms of "sink", while the Pampanito
# record that answers it ranked 22nd (5 October 2026).  A boost, not a filter:
# a boat with no record on the subject still gets the general answer.
# 5.0 measured best of 2, 3, 4, 5 and 8 on 6 October 2026 (with the sink
# synonyms narrowed): sweep and battery unchanged, typed boat questions 9 -> 15
# of 19.
BOAT_BOOST = float(os.getenv("BOAT_BOOST", "5.0"))
# The boost lifts a record about the named boat only if the record also covers
# this share of the question's other words.  Without it, "How many torpedoes
# does the Pampanito carry?" (6 October visitor log) went to "When was the
# Pampanito built?": the two share only the boat's name, and 5x lifted a raw
# match of 6.6 to 59.
BOAT_BOOST_MIN_COVERAGE = float(os.getenv("BOAT_BOOST_MIN_COVERAGE", "0.5"))


def _title_covers_question(q_tokens: List[str], title_text: str) -> bool:
    """Every query token appears in the title, directly or as a synonym.

    This is the confident title match: add_hits gives it the full title boost
    and shorts are capped below it.  One definition so the two cannot drift
    apart.  (The "why" check in synthesize_extractive used it too until
    2 October 2026; it now trusts any faq_ or fix_ top hit.)
    """
    title_toks = set(tokenize(title_text, keep_soft=False))
    q_set = set(q_tokens)
    if not (q_set and title_toks):
        return False
    return all(
        t in title_toks or
        any(syn in title_toks for syn in QUERY_SYNONYMS.get(t, []))
        for t in q_set
    )


def retrieve(
    question_text: str,
    compartment_id: str,
    playhead_time_ms: Optional[int] = None,
    top_k: int = 8,
    museum_id: str = "",
    diag: Optional[Dict[str, Any]] = None,
    manual_only: bool = False,
) -> List[Hit]:
    """
    Local demo retriever:
    - Tour in current compartment gets highest weight.
    - FAQ is global reference, lower weight.
    - Shorts is lowest authority.
    - Stopword-safe overlap scoring.
    - Intent gating to prevent obviously wrong matches.

    When the floor below refuses the question, `diag` (if given) receives the
    record that would have answered, its score and the unexplained weight.

    manual_only searches the 1946 manual alone, with no floor, for
    /admin/manual-search.
    """
    question_text = _question_part(question_text)
    q_tokens = tokenize(question_text, keep_soft=False) or tokenize(question_text)
    q_tokens = remove_compartment_noise(q_tokens, question_text)
    intent = detect_intent(q_tokens, question_text)

    hits: List[Hit] = []
    # faq_/fix_ chunk_ids that earned a title boost this query; shorts stay below them
    _faq_title_boosted: set[str] = set()

    # Terms for comparison-boost: chunk must contain both sides
    _BOTH_MARKS_RE = [
        (re.compile(r"mark\s*14|mk\s*14", re.I), re.compile(r"mark\s*18|mk\s*18", re.I))
    ]

    def _has_both_marks(text: str) -> bool:
        return bool(_BOTH_MARKS_RE[0][0].search(text) and _BOTH_MARKS_RE[0][1].search(text))

    def _get_chunk_title(ch: Dict[str, Any], text: str) -> str:
        explicit_title = (ch.get("title") or "").strip()
        if explicit_title:
            return explicit_title
        raw_paras = [p.strip() for p in re.split(r"\n\n+", text) if p.strip()]
        if raw_paras and raw_paras[0].rstrip().endswith("?"):
            return raw_paras[0]
        return ""

    boats_named = _boats_named(question_text) if BOAT_BOOST != 1.0 else set()
    boat_words: set = set()
    for hull in boats_named:
        boat_words |= set(tokenize(re.sub(r"(?i)^uss\s+", "", str((BOATS.get(hull) or {}).get("name") or ""))))
        boat_words |= {"uss", re.sub(r"\D", "", hull)}
    other_words = [t for t in dict.fromkeys(q_tokens) if t not in boat_words]
    other_weight = sum(_idf(t) for t in other_words)

    def _boat_boost_earned(ch: Dict[str, Any]) -> bool:
        """The record covers enough of the question beyond the boat's name."""
        if BOAT_BOOST_MIN_COVERAGE <= 0 or not other_weight:
            return True
        rec = set(tokenize(" ".join([ch.get("title") or "", ch.get("text") or ""] + _record_phrasings(ch))))
        got = sum(_idf(t) for t in other_words
                  if t in rec or any(s in rec for s in QUERY_SYNONYMS.get(t, [])))
        return got / other_weight >= BOAT_BOOST_MIN_COVERAGE

    normalized_question = re.sub(r"[^a-z0-9\s]", " ", (question_text or "").lower()).split()
    normalized_question_text = " ".join(normalized_question)

    q_lead = _lead_word(question_text)

    def _title_weight(title_text: str, weight: float, phrasing: bool = False) -> tuple:
        """(weight, all-covered?) for a record titled title_text.

        FAQ question-title match bonus: reward titles whose vocabulary
        closely matches the query.  Scale by title coverage so a short,
        specific title like "What is a torpedo?" (coverage=1.0) beats
        "What is in the after torpedo room?" (coverage=0.33) even when both
        contain the only query token "torpedo".
        """
        effective_weight = weight
        all_q_covered = False
        if title_text:
            title_toks = set(tokenize(title_text, keep_soft=False))
            q_set = set(q_tokens)
            if q_set and title_toks:
                # Use synonym-expanded query tokens so e.g. "served"→"assigned"
                # still matches a FAQ title like "How many men were assigned?"
                q_expanded_set = set(expand_query_tokens(q_tokens))
                matched = len(q_expanded_set & title_toks)
                coverage = matched / len(title_toks)  # fraction of title covered by query
                all_q_covered = _title_covers_question(q_tokens, title_text)
                # A phrasing must also be mostly covered by the question: "how
                # big is the boat" searches as "big" alone, and a phrasing "how
                # big is a torpedo" would otherwise cover it entirely.
                if phrasing and coverage < PHRASING_MIN_COVERAGE:
                    all_q_covered = False
                if all_q_covered:
                    # Every query token appears in the title, so the entry
                    # answers the whole question: apply the full boost and
                    # do NOT scale by coverage.  Scaling diluted the match
                    # for titles carrying extra words — "what is a depth
                    # charge" against "What is a depth charge and how did
                    # it work?" lost two thirds of the boost and ranked
                    # below a passing mention in tour narration.
                    effective_weight = max(weight, weight * 4.0)
                elif matched >= max(1, len(q_set) - 1):
                    # Near-exact (all but one): scale 2x by coverage.
                    # Does NOT set _faq_title_boosted: coverage-scaled boosts
                    # can be tiny and wrongly displaced a shorts answer about
                    # bunks with an FAQ about torpedoes (2026-10-01 correction).
                    effective_weight = weight * 2.0 * coverage

            normalized_title_text = " ".join(
                re.sub(r"[^a-z0-9\s]", " ", title_text.lower()).split()
            )
            if normalized_question_text and normalized_question_text == normalized_title_text:
                # Exact FAQ wording should outrank broader topical chunks.
                effective_weight = max(effective_weight, weight * EXACT_TITLE_BOOST)
        if QUESTION_WORD_MATCH != 1.0 and title_text and q_lead and q_lead == _lead_word(title_text):
            effective_weight *= QUESTION_WORD_MATCH
        return effective_weight, all_q_covered

    # helper
    def add_hits(chunks: List[Dict[str, Any]], source_id: str, weight: float, compartment_filter: bool):
        for ch in chunks:
            if compartment_filter and ch.get("compartment_id") != compartment_id:
                continue
            # Asked from a museum's own page, another museum's records are out
            # (Irving, 11 December 2026): on Cobia's page, "Why is she named
            # Cobia?" was answered with Cod's "Why is she named Cod?".  Records
            # with no museum_id compete as before.  Checked before any scoring,
            # so an excluded record leaves no trace in the title boosts.
            if museum_id:
                owner = str(ch.get("museum_id") or "").strip()
                if owner and owner != museum_id:
                    continue

            text = ch.get("text", "") or ""
            title_text = _get_chunk_title(ch, text)

            # Score on the better of title and body.  Gating on the body alone
            # discarded a chunk whose *title* answered the question outright,
            # before any of the title boosts below could run: "What do you mean
            # when you say this is what was considered a submarine?" reduces to
            # the tokens mean/say/considered, none of which appear in that
            # record's body, so it scored zero and was dropped while a record
            # about missiles answered instead.  An FAQ title is the question a
            # visitor asks, so a match there is evidence, not noise.
            # The record's title and its phrasings (other wordings of the same
            # question, written by a curator) are scored alike, and the record
            # takes the best of them.  Phrasings are never shown to visitors.
            body_score = overlap_score(q_tokens, text)
            if body_score <= 0 and not title_text:
                continue
            best = None
            for n, candidate in enumerate([title_text] + _record_phrasings(ch)):
                cs = body_score
                if candidate:
                    cs = max(cs, overlap_score(q_tokens, candidate))
                cw, boosted = _title_weight(candidate, weight, phrasing=n > 0)
                if best is None or cs * cw > best[0] * best[1]:
                    best = (cs, cw, boosted)
            s, effective_weight, boosted = best
            if s <= 0:
                continue

            if not intent_gate(text, intent):
                continue

            if boosted:
                cid = ch.get("chunk_id", "")
                if cid.startswith(("faq_", "fix_")):
                    _faq_title_boosted.add(cid)

            # Asked from a museum's own page, its records come first.  A boost
            # and not a filter for the shared corpus: a visitor on the Cod page
            # still gets it for general submarine questions, and would
            # otherwise be stranded with only whatever has been written about
            # one boat.  (Another museum's records are filtered out above.)
            if museum_id and str(ch.get("museum_id") or "").strip() == museum_id:
                effective_weight *= MUSEUM_BOOST

            # The question names this record's boat: see BOAT_BOOST.
            if (boats_named and str(ch.get("boat") or "").strip() in boats_named
                    and _boat_boost_earned(ch)):
                effective_weight *= BOAT_BOOST

            # For comparison queries, strongly boost chunks that discuss both sides
            if intent.get("wants_mark_compare") and _has_both_marks(text):
                effective_weight = max(effective_weight, weight * 2.5)
                # Extra bonus for chunks that use comparison language (analysis vs enumeration)
                comp_bonus = sum(1 for phrase in COMPARISON_LANGUAGE if phrase in text.lower())
                hits.append((s * effective_weight + comp_bonus, ch, source_id))
                continue

            # For quantity questions, boost chunks that actually contain a number —
            # they are far more likely to directly answer "how many" questions.
            if intent.get("wants_quantity") and re.search(
                r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten"
                r"|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
                r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy"
                r"|eighty|ninety|hundred|thousand|dozen)\b",
                text, re.I
            ):
                effective_weight *= 1.5

            hits.append((s * effective_weight, ch, source_id))

    if manual_only:
        add_hits(FLEETSUB_MANUAL, "fleetsub_manual", weight=1.0, compartment_filter=False)
        hits.sort(key=lambda x: x[0], reverse=True)
        return hits[:top_k]

    # FAQ (global)
    add_hits(FAQ, "dieselsubs_faq", weight=1.2, compartment_filter=False)

    # Shorts (global)
    add_hits(SHORTS, "dieselsubs_shorts", weight=0.8, compartment_filter=False)

    # Shorts never displace a title-matched FAQ: if any faq_/fix_ record earned
    # the all-covered or near-exact boost, cap every shorts record below the
    # lowest such score so reviewed answers always outrank convenience clips.
    if _faq_title_boosted:
        boosted_floor = min(
            s for s, ch, _ in hits
            if ch.get("chunk_id", "") in _faq_title_boosted
        )
        hits = [
            (min(s, boosted_floor * 0.999), ch, src) if src == "dieselsubs_shorts"
            else (s, ch, src)
            for s, ch, src in hits
        ]

    # Fleet Type Submarine manual series (global) – 1946 Navy engineering
    # prose, kept as a primary source.  Lowest weight of any corpus.
    # Never for a one- or two-word question: see SHORT_QUERY_WORDS.
    if not (SHORT_QUERY_NO_MANUAL and _is_short_query(question_text)):
        add_hits(FLEETSUB_MANUAL, "fleetsub_manual",
                 weight=FLEETSUB_MANUAL_WEIGHT, compartment_filter=False)

    # United States Submarine Losses, WWII (global) — memorial/historical
    # primary source: dedication, introduction, notes, and lost-sub list.
    add_hits(SUB_LOSSES, "sub_losses_wwii",
             weight=SUB_LOSSES_WEIGHT, compartment_filter=False)

    hits.sort(key=lambda x: x[0], reverse=True)
    hits = hits[:top_k]
    if hits:
        unanswered, unexplained = _question_unanswered(q_tokens, hits[0][1])
        if unanswered:
            if diag is not None:
                diag.update({"top_id": hits[0][1].get("chunk_id"),
                             "top_score": round(hits[0][0], 2),
                             "unexplained": round(unexplained, 2)})
            return []
    return hits


# A visitor often says something before asking: "My grandfather served on a
# sub in the Pacific. How deep could they dive?"  Searched whole, the preamble
# chose the record for 6 of 10 such questions and pushed 8 of 10 over the
# unexplained-weight floor (6 October 2026).  When statements come before the
# first question sentence, search from that sentence on.  The split does not
# break after an initial ("U. S."), and a question that leans on what came
# before ("What was that for?", under two content words) keeps the whole text.
# A boat named only in the preamble is carried into the question: "My uncle
# served on Cod. What did his boat sink?" is searched as "... sink? Cod".
#
# Typed with no punctuation at all ("my grandfather served on a sub how deep
# could they dive"), the question starts at its last what, how, why or who.
# Where, when and which are left out: they join clauses ("did the hull creak
# when they went deep").  Measured 6 October 2026: 4 of 5 such questions get
# their plain form's answer; no FAQ title, battery row or logged visitor
# question changes.
_SENTENCE_SPLIT_RE = re.compile(r"(?<![\s.][A-Za-z]\.)(?<=[.!?])\s+")
_QUESTION_WORD_RE = re.compile(r"\b(what|how|why|who)\b", re.I)


def _question_part(question_text: str) -> str:
    q = (question_text or "").strip()
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(q) if p.strip()]
    if len(parts) >= 2:
        first = next((i for i, p in enumerate(parts) if p.endswith("?")), None)
        if not first:
            return q
        tail = " ".join(parts[first:])
    elif not re.search(r"[.!?]", q[:-1]):
        starts = [m.start() for m in _QUESTION_WORD_RE.finditer(q)]
        if not starts or starts[-1] == 0:
            return q
        tail = q[starts[-1]:]
    else:
        return q
    carried = sorted(_boats_named(q) - _boats_named(tail))
    names = [re.sub(r"(?i)^uss\s+", "", str((BOATS.get(h) or {}).get("name") or "")).strip()
             for h in carried]
    tail = " ".join([tail] + [n for n in names if n])
    return tail if len(tokenize(tail, keep_soft=False)) >= 2 else q


# A score is not evidence that the question was answered.  Scores sum idf over
# matched words without normalising for question length, so a long joke that
# brushes six common words ("If an average museum guide gave a tour of a diving
# submarine, does that make them a decent descent docent?", 13.6) outscores a
# real one-word question ("did WWII subs have GPS", 6.2), and no score floor
# can refuse the first without refusing the second.  What separates them is
# how much of the question the answering record actually mentions.
#
#   coverage     idf-weighted share of the question's words found in the top
#                record's title or text, synonyms included.  The joke: 0.07.
#                Lowest correctly answered golden question: 0.20.
#   unexplained  idf weight of the question's words the record never mentions,
#                personal pronouns not counted ("Where do you store your
#                trash?" is a real question).  7.0 refuses "Why was the sail
#                fairwater cut down?" (10.1), which no record answers, and no
#                correctly answered battery question or FAQ title.  Words, not
#                scores, so the boat and title boosts play no part.  See the
#                Decisions log, 6 October 2026.
#
# Either one shows the visitor FALLBACK_ANSWER and logs the question.
MIN_QUESTION_COVERAGE = float(os.getenv("MIN_QUESTION_COVERAGE", "0.15"))
MAX_UNEXPLAINED_IDF = float(os.getenv("MAX_UNEXPLAINED_IDF", "7.0"))
_UNEXPLAINED_EXEMPT = frozenset(
    "you your my our their his her its i me we us them they".split())
# Word for word what nothits.mp3 says: Ask the Docent plays it on any refusal,
# then listens for yes or no and asks for an email address or phone number.
FALLBACK_ANSWER = ("I don't have an answer for that right now, but I can pass it along to "
                   "our historians and get back to you by email or text. "
                   "Would you like me to do that?")


PHRASING_MIN_COVERAGE = float(os.getenv("PHRASING_MIN_COVERAGE", "0.67"))
# "when" and "where" are stopwords, so "When was the Pampanito built?" and
# "Where was the Pampanito built?" are the same search.  A title opening with
# the question's own when or where gets a small edge to break that tie.  Other
# question words were measured and rejected, 6 October 2026: at 1.1 they moved
# three visitor answers and broke the Balao vs Gato question.
QUESTION_WORD_MATCH = float(os.getenv("QUESTION_WORD_MATCH", "1.1"))
_LEAD_WORDS = {"when", "where"}


def _lead_word(text: str) -> str:
    """The question word a question or title opens with, if any."""
    words = re.findall(r"[a-z']+", (text or "").lower())
    return words[0] if words and words[0] in _LEAD_WORDS else ""


# One- and two-word questions ("dirty", "deck", "uss razorback").  In the
# 6 October visitor log, 13 of the 22 that were answered got the wrong record:
# covering one word is no evidence of answering the question.  A short query
# gets a prompt to ask in full, with the records its words best match as
# suggestions (SHORT_QUERY_PROMPT), and is never answered from the 1946 manual
# (SHORT_QUERY_NO_MANUAL), whose eight answers to single words in that log were
# all about something else ("floor" was a vent pipe).
SHORT_QUERY_WORDS = int(os.getenv("SHORT_QUERY_WORDS", "2"))
SHORT_QUERY_PROMPT = _env_flag("SHORT_QUERY_PROMPT", "1")
SHORT_QUERY_NO_MANUAL = _env_flag("SHORT_QUERY_NO_MANUAL", "1")
# Neutral about where the suggestions appear: above the answer on Ask the
# Docent, below it on museum pages (Irving, 9 October 2026).
SHORT_QUERY_ANSWER = "Please ask that as a full question, or try one of these."
SHORT_QUERY_ANSWER_ALONE = "Please ask that as a full question."


def _is_short_query(question_text: str) -> bool:
    words = re.findall(r"[A-Za-z0-9]+", question_text or "")
    return 0 < len(words) <= SHORT_QUERY_WORDS


def _record_phrasings(ch: Dict[str, Any]) -> List[str]:
    """Other wordings of a record's question, written by a curator.

    Only faq_ and fix_ records carry them; anything else is ignored, so a
    phrasing cannot lift an unreviewed draft or a short.
    """
    if not str(ch.get("chunk_id", "")).startswith(("faq_", "fix_")):
        return []
    raw = ch.get("phrasings") or []
    return [p.strip() for p in raw if isinstance(p, str) and p.strip()] if isinstance(raw, list) else []


def _question_unanswered(q_tokens: List[str], ch: Dict[str, Any]) -> Tuple[bool, float]:
    """(refuse?, unexplained weight) for the record that would answer.

    A word in one of the record's phrasings counts as explained: a curator
    has said the record answers that wording.
    """
    if not q_tokens:
        return False, 0.0
    rec = set(tokenize(" ".join([ch.get("title") or "", ch.get("text") or ""] + _record_phrasings(ch))))
    total = missing = unexplained = 0.0
    for t in dict.fromkeys(q_tokens):
        w = _idf(t)
        total += w
        if t not in rec and not any(s in rec for s in QUERY_SYNONYMS.get(t, [])):
            missing += w
            if t not in _UNEXPLAINED_EXEMPT:
                unexplained += w
    if total and (total - missing) / total < MIN_QUESTION_COVERAGE:
        return True, unexplained
    return bool(MAX_UNEXPLAINED_IDF) and unexplained >= MAX_UNEXPLAINED_IDF, unexplained


# ------------------------------------------------------------
# Synthesis: Extractive now, OpenAI later (stubbed)
# ------------------------------------------------------------

def html_to_speakable(value: str) -> str:
    """Convert rich-text FAQ HTML into plain prose with paragraph breaks.

    FAQ entries are authored in the admin rich-text editor and stored as HTML;
    that stored markup is the source of truth for editing and must not be
    rewritten on disk.  Answers, however, are spoken aloud and rendered as
    plain text, so tags have to come out at synthesis time.

    Block-level closers become blank lines.  This matters beyond cosmetics:
    much of the FAQ corpus is stored as a single line with no newlines at all,
    which defeats every downstream routine that works paragraph- or
    line-at-a-time (see clean_for_audio) and could blank an entire answer.
    """
    if not value:
        return ""
    if not re.search(r"</?[a-z][^>]*>|&(?:nbsp|amp|lt|gt|quot|#39);", value, re.I):
        return value
    v = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", value, flags=re.I | re.S)
    # Newlines inside HTML source are insignificant whitespace — Word and Quill
    # both hard-wrap their markup mid-sentence.  Collapse them before inserting
    # our own breaks, or the wrapping leaks into the spoken answer.
    v = re.sub(r"\s+", " ", v)
    v = re.sub(r"<br\s*/?>", "\n", v, flags=re.I)
    v = re.sub(r"</(p|div|li|h[1-6]|tr|blockquote)\s*>", "\n\n", v, flags=re.I)
    v = re.sub(r"<li\b[^>]*>", "• ", v, flags=re.I)
    v = re.sub(r"<[^>]+>", "", v)
    v = html.unescape(v).replace("\xa0", " ")
    v = re.sub(r"[ \t]+", " ", v)
    v = re.sub(r" *\n *", "\n", v)
    v = re.sub(r"\n{3,}", "\n\n", v)
    return v.strip()


def chunk_display_text(ch: Dict[str, Any]) -> str:
    """Speakable text for a retrieved chunk, with any stored HTML removed."""
    return html_to_speakable(ch.get("text", "") or "")


def split_sentences(text: str) -> List[str]:
    # Normalize non-breaking spaces; split on whitespace after .!?
    # OR on a period immediately followed by a capital letter (no space in corpus text)
    text = (text or "").replace("\xa0", " ").strip()
    # Protect "U. S." / "U.S." so the split cannot cut it in two.  The "S."
    # fragment fell under the 3-character floor and was dropped, so answers drawn
    # from the 88 records using "U. S." read "U. submarines" or lost it entirely.
    text = re.sub(r"\bU\.\s?S\.", "U\u2024S\u2024", text)
    parts = re.split(r"(?<=[.!?])\s+|(?<=[.!?])(?=[A-Z])", text)
    return [p.strip().replace("U\u2024S\u2024", "U. S.") for p in parts if p.strip()]


def best_sentences(text: str, want_terms: List[str], max_sentences: int = 2) -> List[str]:
    """
    Extract up to max_sentences sentences that contain the most want_terms.
    """
    want_terms_l = [w.lower() for w in want_terms]
    sents = split_sentences(text)
    scored: List[Tuple[int, str]] = []
    for s in sents:
        sl = s.lower()
        sc = sum(1 for w in want_terms_l if w in sl)
        if sc > 0:
            scored.append((sc, s))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [s for _, s in scored[:max_sentences]]


# ── Supplementary video attachments ──────────────────────────────────────────
# A record may carry a video that illustrates its answer — oral-history
# testimony, museum footage.  Third-party clips are embedded from the host
# rather than copied into web/videos/, so the file, the rights, and any takedown
# stay with the uploader; see docs/MediaRightsReview.md.  The answer text has to
# stand on its own: an uploader can pull a video at any time, and when that
# happens the embed goes dark while the answer still reads.
# Shared by every field that ends up in an href or an iframe src.  Anything that
# isn't plainly http(s) is rejected: these records are editable through the admin
# screens and by hand, so a "javascript:" URL would be a script-injection path
# into visitors' pages rather than a merely broken link.
_SAFE_LINK_SCHEME_RE = re.compile(r"^https?://", re.I)


# ── Content rights ───────────────────────────────────────────────────────────
# Museum material is licensed to this project by the institution that holds it,
# not owned outright.  Permission can be given for one use, limited in time, or
# withdrawn on a phone call, and it differs per asset: one family may object to
# a relative's interview while the others stand.  With a single museum that is
# a conversation you keep in your head; across twenty it has to be data.
#
# So every asset records who it belongs to and what was agreed, and one gate
# decides whether it may be shown.  Showing something we have not cleared is the
# failure this exists to prevent.
#
#   museum_id       joins corpora/museums.jsonl
#   rights_status   granted | pending | withheld
#   rights_note     the basis, in words, e.g. who agreed and when
#   rights_expires  ISO date after which permission lapses (optional)

RIGHTS_GRANTED = "granted"          # the holder gave us permission
RIGHTS_NOT_REQUIRED = "not_required"  # no permission needed for this use
RIGHTS_PENDING = "pending"          # asked, or intending to ask; not yet cleared
RIGHTS_WITHHELD = "withheld"        # refused, withdrawn, or a takedown honoured
_RIGHTS_KNOWN = {RIGHTS_GRANTED, RIGHTS_NOT_REQUIRED, RIGHTS_PENDING, RIGHTS_WITHHELD}
# The two that may be shown.  not_required is distinct from granted on purpose:
# linking out to an institution's own public page is not something they grant us,
# and recording it as a grant would misstate what we hold when someone later
# asks what our permission for it was.
_RIGHTS_CLEARED = {RIGHTS_GRANTED, RIGHTS_NOT_REQUIRED}

# Records written before these fields existed carry no status and are already
# live, so an absent status keeps today's behaviour rather than blanking the
# site the moment this ships.  Once every asset has been reviewed, a deployment
# should fail closed instead: RIGHTS_STRICT=true treats "unrecorded" as "not
# cleared", which is the safer default but only after the review is done.
RIGHTS_STRICT = _env_flag("RIGHTS_STRICT")


def _rights_state(entry: Dict[str, Any]) -> Tuple[bool, str, str]:
    """Return (cleared, status, reason) for one asset.

    `reason` is empty when cleared and otherwise says why not, so the admin
    report can explain itself rather than just hiding things.
    """
    status = str(entry.get("rights_status") or "").strip().lower()

    if not status:
        if RIGHTS_STRICT:
            return False, "unrecorded", "no rights_status recorded, and RIGHTS_STRICT is on"
        return True, "unrecorded", ""

    if status not in _RIGHTS_KNOWN:
        # Don't guess. An unrecognised value is a typo or a half-finished edit,
        # and the safe reading of "I can't tell" is "don't publish it".
        return False, status, f"unrecognised rights_status {status!r}"

    if status not in _RIGHTS_CLEARED:
        return False, status, f"rights_status is {status}"

    expires = str(entry.get("rights_expires") or "").strip()
    if expires:
        try:
            lapsed = _date.fromisoformat(expires) < _date.today()
        except ValueError:
            return False, "invalid", f"rights_expires is not an ISO date: {expires!r}"
        if lapsed:
            return False, "expired", f"permission lapsed on {expires}"

    return True, status, ""


def _rights_cleared(entry: Dict[str, Any]) -> bool:
    """True when this asset may be served to the public."""
    return _rights_state(entry)[0]

_YT_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)

# A URL ending in a media extension is a file we serve, not a page to frame.
_MEDIA_FILE_RE = re.compile(r"\.(mp4|m4v|mov|webm|ogv)$", re.I)


def _video_payload(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Normalize a record's video_* fields into an embeddable payload, or None.

    YouTube links are rewritten to the youtube-nocookie host: a standard embed
    sets YouTube's tracking cookie on a museum page for visitors who never
    opted into it.  A non-YouTube URL is passed through untouched so this isn't
    locked to one host.
    """
    raw_url = (entry.get("video_url") or "").strip()
    # Only http(s) may reach an iframe src.  Records are editable through the
    # admin screens and hand-maintained in videos.jsonl, so a "javascript:" URL
    # is a live script-injection path into every visitor's page, not a typo that
    # merely renders a broken embed.  Reject rather than pass through.
    if not raw_url or not _SAFE_LINK_SCHEME_RE.match(raw_url):
        return None
    # Rights are checked here rather than at each call site because this is the
    # single place a video becomes something a visitor can play. /admin/videos
    # deliberately reads raw records instead, so a curator can still see and fix
    # an asset the public page is withholding.
    if not _rights_cleared(entry):
        return None
    try:
        start = int(entry.get("video_start") or 0)
    except (TypeError, ValueError):
        start = 0
    match = _YT_ID_RE.search(raw_url)
    if match:
        embed_url = f"https://www.youtube-nocookie.com/embed/{match.group(1)}?rel=0"
        if start > 0:
            embed_url += f"&start={start}"
        kind = "embed"
    else:
        embed_url = raw_url
        # A media file we host ourselves plays in a <video> element, not an
        # iframe: real controls, no third party, and it keeps working where a
        # phone can't reach the open internet -- which inside a steel hull is
        # most places.  #t= is the direct-file equivalent of YouTube's start.
        kind = "file" if _MEDIA_FILE_RE.search(raw_url.split("?", 1)[0]) else "embed"
        if kind == "file" and start > 0:
            embed_url += f"#t={start}"
    channel_name = (entry.get("channel_name") or entry.get("video_credit") or "").strip()
    channel_url = (entry.get("channel_url") or entry.get("video_credit_url") or "").strip()
    return {
        "kind": kind,
        "embed_url": embed_url,
        "watch_url": raw_url,
        "thumbnail_url": (entry.get("thumbnail_url") or "").strip(),
        "caption": (entry.get("video_caption") or "").strip(),
        "credit": (entry.get("video_credit") or "").strip(),
        "credit_url": (entry.get("video_credit_url") or "").strip(),
        "channel_name": channel_name,
        "channel_url": channel_url,
        "start": start,
    }


def _faq_video_source(entry: Dict[str, Any],
                      library: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The record _video_payload should read for a FAQ's video.

    A FAQ that names a video from the library (video_id) gets the library's
    URL, credit and rights, read fresh each time, so a rights change in the
    library reaches every answer that plays the video.  The FAQ keeps only its
    own start time and caption.  A video_id the library no longer holds shows
    nothing.  A FAQ without video_id is read as it stands: faq_1088 carries
    its video's fields itself, from before the library link existed.
    """
    video_id = str(entry.get("video_id") or "").strip()
    if not video_id:
        return entry
    if library is None:
        library = {str(v.get("id") or ""): v for v in _load_videos_raw()}
    video = library.get(video_id)
    if not video:
        return {}
    merged = dict(video)
    for field in ("video_start", "video_caption"):
        if entry.get(field) not in (None, ""):
            merged[field] = entry[field]
    return merged


def _video_start_for_storage(raw: Any) -> Optional[int]:
    """Seconds into the video, or None to start at the beginning."""
    if raw in (None, ""):
        return None
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="video_start must be a whole number of seconds")


# ── Related outside sources ──────────────────────────────────────────────────
# A referral, not a reproduction.  Some material we'd like visitors to hear can't
# be hosted or embedded: Veterans History Project oral histories, for instance,
# are held by the Library of Congress but the veterans retain copyright, and LoC
# states it "cannot give or deny permission" to republish them.  A hyperlink to
# the holding institution's own page carries none of that exposure, so a record
# can point at such material without our copying a byte of it.


RIGHTS_FIELDS = ("museum_id", "rights_status", "rights_note", "rights_expires")


PHRASINGS_MAX = 20
PHRASING_MAX_CHARS = 200


def _phrasings_for_storage(raw: Any) -> List[str]:
    """Validate a record's phrasings for storage: plain-text questions only.

    Rejected at write time, like related_links, so a bad value never persists.
    Duplicates (ignoring case and spacing) are dropped; an empty list is valid
    and clears the field.
    """
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise HTTPException(status_code=400, detail="phrasings must be a list of strings")
    kept: List[str] = []
    seen: set = set()
    for p in raw:
        p = " ".join(p.split())
        if not p:
            continue
        if "<" in p or ">" in p:
            raise HTTPException(status_code=400, detail=f"phrasings are plain text, no HTML: {p[:60]!r}")
        if len(p) > PHRASING_MAX_CHARS:
            raise HTTPException(status_code=400,
                                detail=f"each phrasing is at most {PHRASING_MAX_CHARS} characters: {p[:60]!r}")
        if p.lower() not in seen:
            seen.add(p.lower())
            kept.append(p)
    if len(kept) > PHRASINGS_MAX:
        raise HTTPException(status_code=400, detail=f"at most {PHRASINGS_MAX} phrasings per record")
    return kept


def _related_links_for_storage(raw: Any) -> List[Dict[str, Any]]:
    """Validate related_links for writing to disk.

    Separate from the serving view on purpose.  This is what an admin save is
    stored as, so it must keep every link the curator sent -- including ones
    currently withheld, which still need a record -- and must carry the rights
    fields through.  Filtering belongs at serve time, not at write time: a save
    that quietly dropped a withheld link would destroy the very thing saying we
    may not show it.

    The URL scheme is checked rather than trusted, because these records are
    editable through the admin screens and a pasted ``javascript:`` URL would
    otherwise reach an href.
    """
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = (item.get("url") or "").strip()
        if not url or not _SAFE_LINK_SCHEME_RE.match(url):
            continue
        link: Dict[str, Any] = {
            "url": url,
            "label": (item.get("label") or "").strip() or url,
            # Holding institutions often prescribe an exact citation format;
            # VHP does, down to the collection ID.  Carry it verbatim.
            "citation": (item.get("citation") or "").strip(),
        }
        for field in RIGHTS_FIELDS:
            value = item.get(field)
            value = value.strip() if isinstance(value, str) else value
            if value:
                link[field] = value
        out.append(link)
    return out


def _related_links_payload(entry: Dict[str, Any]) -> List[Dict[str, str]]:
    """The renderable view of a record's related_links.

    Rights are per link, not per record: three oral histories on one answer can
    be held by three institutions, and one may be withdrawn while the others
    stand.
    """
    return [
        {"url": link["url"], "label": link["label"], "citation": link["citation"]}
        for link in _related_links_for_storage(entry.get("related_links"))
        if _rights_cleared(link)
    ]


def synthesize_extractive(
    question_text: str,
    hits: List[Hit]
) -> Dict[str, Any]:
    """
    Demo-friendly "docent-ish" answer without an LLM:
    - From the top-ranked chunk, extract sentences in their original order,
      preserving narrative flow and context-setting sentences.
    - Skips any leading title/question line (ends with '?').
    - Supplements with 1-2 sentences from a second chunk if needed.
    """
    q_tokens = tokenize(question_text, keep_soft=False) or tokenize(question_text)
    q_tokens = remove_compartment_noise(q_tokens, question_text)
    intent = detect_intent(q_tokens, question_text)

    if intent.get("wants_mark_compare"):
        want_terms = MARK_COMPARE_SIGNAL_TERMS
    else:
        # Expand query terms with synonyms so sentence filtering can match
        # corpus vocabulary that differs from the user's phrasing
        # (e.g. "eat" matches "ate", "galley", "food" etc.)
        want_terms = expand_query_tokens([t for t in q_tokens if len(t) > 2])
    want_terms_l = [w.lower() for w in want_terms]

    def chunk_sentences(ch: Dict[str, Any]) -> List[str]:
        """Sentences in original order; leading FAQ question paragraph dropped.

        FAQ entries have the question as the first paragraph, separated by a
        blank line from the answer body.  Split on double-newlines first so
        abbreviations like 'U. S.' don't leave stray fragments behind.
        """
        text = chunk_display_text(ch)
        # Drop the leading question / title paragraph (ends with '?')
        paragraphs = [p.strip() for p in re.split(r"\n\n+", text) if p.strip()]
        if paragraphs and paragraphs[0].rstrip().endswith("?"):
            text = "\n\n".join(paragraphs[1:])
        sents = split_sentences(text)
        return [s for s in sents if len(s.strip()) >= 3]

    used_sentences: List[str] = []
    citations: List[Dict[str, Any]] = []
    faq_question: Optional[str] = None
    faq_body: Optional[str] = None  # paragraph-structured body, set for FAQ chunks
    faq_chunk_id: Optional[str] = None  # e.g. "faq_591", returned to client for display

    # Primary chunk: sentences in original order, but for tour chunks
    # restrict to sentences containing at least one query term so a chunk
    # that only mentions "periscopes" in passing doesn't flood the answer
    # with unrelated content.  FAQ/shorts keep their full paragraph body.
    if hits:
        _, ch, source_id = hits[0]
        # For FAQ chunks: capture the question and build a paragraph-structured body
        if ch.get("doc_type") in ("dieselsubs_faq", "dieselsubs_shorts"):
            faq_chunk_id = ch.get("chunk_id") or None
            raw_text = chunk_display_text(ch)
            raw_paragraphs = [p.strip() for p in re.split(r"\n\n+", raw_text) if p.strip()]
            if raw_paragraphs and raw_paragraphs[0].rstrip().endswith("?"):
                faq_question = raw_paragraphs[0].strip()
                answer_paragraphs = raw_paragraphs[1:]
            else:
                answer_paragraphs = raw_paragraphs
            # Build body: sentences within each paragraph joined by space,
            # paragraphs separated by \n\n
            # List paragraphs (numbered/bulleted) are preserved verbatim.
            def is_list_para(p: str) -> bool:
                lines = [l for l in p.splitlines() if l.strip()]
                if len(lines) < 2:
                    return False
                return (all(re.match(r"^\d+\.\s", l) for l in lines) or
                        all(l.startswith("•") for l in lines))

            # Detect ASCII-art / diagram paragraphs that are visual-only and
            # unreadable as audio.  Examples:
            #   [Engine] [Generator] ==> [Cubicle] ==> [Main Motors]
            #   A --> B --> C
            _DIAGRAM_RE = re.compile(
                r"(\[\w[\w\s]*\].*==>)"   # [Foo] ==> style
                r"|(==>|-->|\|\s*\||\+-+\+)"  # arrows / box-drawing
                r"|(^\s*\[[\w\s]+\](\s*\[[\w\s]+\])+\s*$)",  # only [Brack] tokens
                re.MULTILINE,
            )

            def is_diagram_para(p: str) -> bool:
                """True if the paragraph is an ASCII diagram, not speakable prose."""
                return bool(_DIAGRAM_RE.search(p))

            # None marks a paragraph that was dropped, so a lead-in such as
            # "The after torpedo room includes:" is kept when the list it
            # introduces survives and dropped only when that list was removed.
            built: List[Optional[str]] = []
            for para in answer_paragraphs:
                # Skip un-speakable ASCII diagrams entirely
                if is_diagram_para(para):
                    built.append(None)
                    continue
                if is_list_para(para):
                    built.append(para.strip())
                    continue
                sents = [s for s in split_sentences(para) if len(s.strip()) >= 3]
                # The 3-character floor removes split fragments inside prose.  A
                # paragraph that is short as a whole is a table cell ("41", "-")
                # and has to stay, or the row totals read against the wrong rows.
                if not sents and para.strip():
                    sents = [para.strip()]
                built.append(" ".join(sents) if sents else None)
            result_paras: List[str] = []
            for i, para in enumerate(built):
                if para is None:
                    continue
                nxt = built[i + 1] if i + 1 < len(built) else None
                if para.rstrip().endswith(":") and len(split_sentences(para)) == 1 and nxt is None:
                    continue
                result_paras.append(para)
            faq_body = "\n\n".join(result_paras).strip()
            sents = chunk_sentences(ch)
            used_sentences = sents
        else:
            # Tour / shorts chunk: only keep sentences that contain a query term.
            # This prevents a chunk that mentions a term in passing from flooding
            # the answer with off-topic content.
            sents = chunk_sentences(ch)
            if want_terms_l:
                filtered = [s for s in sents if any(w in s.lower() for w in want_terms_l)]
            else:
                filtered = sents
            used_sentences = filtered  # may be empty; secondary loop will supplement
        if used_sentences:
            citations.append({
                "source_id": source_id,
                "display_citation": ch.get("display_citation"),
                "chunk_id": ch.get("chunk_id"),
                "source_url": ch.get("source_url"),
            })

    # Secondary chunk: supplement if primary is thin.
    # Do not append a second chunk onto a FAQ answer body — for exact FAQ-style
    # questions that produces mixed answers like the right FAQ followed by an
    # unrelated generic explanation from another chunk.
    # Also skip if this is a quantity question and the primary already contains
    # a number — the answer is complete and supplementing adds off-topic content.
    _primary_has_number = bool(re.search(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten"
        r"|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
        r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy"
        r"|eighty|ninety|hundred|thousand|dozen|thirty-six|twenty-four)\b",
        " ".join(used_sentences), re.I
    ))
    if faq_body is None and len(used_sentences) < 3 and len(hits) > 1 and not (intent.get("wants_quantity") and _primary_has_number):
        seen_norm = {re.sub(r"\s+", " ", s.strip().lower()) for s in used_sentences}
        for _, ch2, src2 in hits[1:]:
            sents2 = chunk_sentences(ch2)
            new = [
                s for s in sents2
                if re.sub(r"\s+", " ", s.strip().lower()) not in seen_norm
                and any(w in s.lower() for w in want_terms_l)
            ]
            if new:
                used_sentences.extend(new)
                citations.append({
                    "source_id": src2,
                    "display_citation": ch2.get("display_citation"),
                    "chunk_id": ch2.get("chunk_id"),
                    "source_url": ch2.get("source_url"),
                })
                break

    if not used_sentences:
        # fallback: try any hit that has sentences containing query terms
        for _, ch_fb, src_fb in hits:
            sents_fb = split_sentences(chunk_display_text(ch_fb))
            rel = [s for s in sents_fb if any(w in s.lower() for w in want_terms_l)] if want_terms_l else sents_fb[:2]
            if rel:
                used_sentences = rel[:3]
                citations = [{
                    "source_id": src_fb,
                    "display_citation": ch_fb.get("display_citation"),
                    "chunk_id": ch_fb.get("chunk_id"),
                    "source_url": ch_fb.get("source_url"),
                }]
                break
        # absolute last resort: first two sentences of the top chunk
        if not used_sentences:
            _, ch, source_id = hits[0]
            sents = split_sentences(chunk_display_text(ch))
            used_sentences = sents[:2] if sents else ["(No text available in retrieved chunk.)"]
            citations = [{
                "source_id": source_id,
                "display_citation": ch.get("display_citation"),
                "chunk_id": ch.get("chunk_id"),
                "source_url": ch.get("source_url"),
            }]

    # Most FAQ records keep the question in `title`, not in the text, so
    # faq_question is usually None.  The body must still be used: joining
    # used_sentences flattened every paragraph break but the one after a
    # "The basic process is:" lead-in, and clean_for_audio then deleted the
    # whole opening as a dangling header.  faq_1114 lost its trash paragraph
    # that way and opened on the after torpedo room flushing list.
    if faq_body:
        answer_short = (faq_question + "\n\n" + faq_body) if faq_question else faq_body
    else:
        answer_short = " ".join(used_sentences).strip()

    # Answers drawn from the Fleet Type Submarine manuals are 1946 Navy
    # engineering prose, not museum-authored narration, and without a lead-in
    # they reach the visitor in the docent's own voice with nothing marking the
    # difference.  Name the manual the text actually came from.
    if citations and answer_short and citations[0].get("source_id") == "fleetsub_manual":
        used_chunk_id = citations[0].get("chunk_id")
        man_ch = next((c for c in FLEETSUB_MANUAL if c.get("chunk_id") == used_chunk_id), None)
        manual_name = (man_ch or {}).get("manual", "").strip()
        if manual_name:
            answer_short = f"From the Navy's 1946 manual {manual_name}\n\n{answer_short}"
        else:
            answer_short = f"From the Navy's 1946 fleet submarine manuals\n\n{answer_short}"
    # ── Audio-safety pass ────────────────────────────────────────────────────
    # Strip any diagram lines, ASCII-art, and orphaned colon-headers that
    # may have leaked through from long FAQ chunks.  Applied per-line so we
    # don't accidentally drop valid prose containing an arrow in a sentence.
    _DIAGRAM_LINE_RE = re.compile(
        r"==>|-->"                          # arrow diagrams
        r"|\[[A-Z][\w\s]{0,20}\].{0,40}\["  # [Foo] ... [Bar] bracket chains
        r"|^\s*[|+][-+|]+[|+]\s*$"          # box-drawing lines
        r"|^Note\s*:\s*$",                  # bare "NOTE :" headers; a NOTE with text is content
        re.IGNORECASE,
    )

    def clean_for_audio(text: str) -> str:
        """Remove lines that are diagrams, ASCII art, or dangling colon-headers."""
        kept: List[Optional[str]] = []
        for para in re.split(r"\n\n+", text):
            out_lines: List[str] = []
            for line in para.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                # Drop diagram / ASCII-art lines
                if _DIAGRAM_LINE_RE.search(stripped):
                    continue
                # Drop orphaned paragraph-header lines (end with ':',
                # contain no full sentence, and are the only line)
                out_lines.append(line)
            joined = "\n".join(out_lines).strip()
            kept.append(joined or None)
        # Drop a paragraph that is only a header (one sentence ending with
        # ':') when what it introduced is gone.  A header followed by its list
        # stays, and a paragraph of several sentences that happens to end in
        # ':' is prose, not a header.
        out_paras: List[str] = []
        for i, para in enumerate(kept):
            if para is None:
                continue
            nxt = kept[i + 1] if i + 1 < len(kept) else None
            is_header = (len(para.splitlines()) == 1 and para.rstrip().endswith(":")
                         and len(split_sentences(para)) == 1)
            if is_header and nxt is None:
                continue
            out_paras.append(para)
        return "\n\n".join(out_paras)

    answer_short = clean_for_audio(answer_short)

    # Remove spoken filler words that appear in oral-history transcripts.
    # Patterns handled:
    #   "uh,"  "uh."  "uh "      → dropped with surrounding punctuation/space
    #   ", uh,"  ", uh "         → comma cleaned up
    #   "I, uh, said"            → "I said"
    def clean_speech_fillers(text: str) -> str:
        # Fillers surrounded by commas:  ", uh,"  → ","
        text = re.sub(r",\s*\b(uh|um|er|ah|uhh|umm)\b\s*,", ",", text, flags=re.I)
        # Filler at start of sentence or after comma with trailing comma/space
        text = re.sub(r"(?<![a-z])\b(uh|um|er|ah|uhh|umm)\b[,\s]+", " ", text, flags=re.I)
        # Filler at end before punctuation
        text = re.sub(r",?\s*\b(uh|um|er|ah|uhh|umm)\b\s*(?=[.!?])", "", text, flags=re.I)
        # Dangling leading comma after removal:  ", said" → " said"
        text = re.sub(r"\s*,\s*,", ",", text)
        # Clean up extra spaces
        text = re.sub(r"  +", " ", text)
        return text.strip()

    answer_short = clean_speech_fillers(answer_short)

    # For "why" questions: if the answer contains none of the causal markers
    # that would indicate an actual explanation, the retrieved content is off-topic.
    # Return a refusal rather than a misleading answer.
    CAUSAL_MARKERS = [
        "because", "reason", "reasons", "in order to", "caused", "cause",
        "due to", "led to", "motivated", "motive", "objective", "strategy",
        "provoked", "prompted", "intent", "intended", "wanted to", "sought",
        "goal", "aim", "embargo", "retaliation", "threat", "feared",
        "since", "so that", "designed to", "meant to", "required to",
    ]
    # A record whose title covers the whole question is the answer, whether or
    # not its prose happens to use a causal word.  Without this, eight records
    # that answer their own "why" titles were swapped for a neighbour's text:
    # "Why does Pampanito have the number 383?" read faq_1070's.  The check is
    # also triggered by "cause" or "reason" anywhere in a question, which is
    # how "Did the added pressure ever cause an issue?" (faq_1321) reached it.
    #
    # Trusting only a full title match was not enough.  181 answerable records
    # use none of these words, so any "why" question that did not repeat its
    # record's title word for word was handed to the first lower-ranked hit
    # with a stray "since" or "aim": on 2 October 2026 "Why exactly is there a
    # broom on the periscope shears..." read faq_1170, on oxygen.  A curated
    # record ranked first is the answer; a causal word is not evidence that a
    # neighbour is more relevant.  The check now applies only when the top hit
    # is not a faq_ or fix_ record.
    _top = hits[0][1] if hits else {}
    _curated_top = str(_top.get("chunk_id", "")).startswith(("faq_", "fix_"))
    if intent.get("is_why_question") and not _curated_top:
        answer_lower = answer_short.lower()
        has_causal = any(m in answer_lower for m in CAUSAL_MARKERS)
        if not has_causal:
            # The top-ranked chunk doesn't answer the "why". Scan remaining
            # hits for any chunk whose text contains causal language and
            # rebuild the answer from that instead of returning a refusal.
            rebuilt = False
            for _, ch_why, src_why in hits:
                text_why = (ch_why.get("text", "") or "").lower()
                if any(m in text_why for m in CAUSAL_MARKERS):
                    # Found a causal chunk — synthesise from it directly.
                    raw_text = chunk_display_text(ch_why)
                    raw_paras = [p.strip() for p in re.split(r"\n\n+", raw_text) if p.strip()]
                    if raw_paras and raw_paras[0].rstrip().endswith("?"):
                        faq_question = raw_paras[0].strip()
                        body_paras = raw_paras[1:]
                    else:
                        faq_question = None
                        body_paras = raw_paras
                    body = "\n\n".join(p.strip() for p in body_paras if p.strip())
                    if faq_question:
                        answer_short = faq_question + "\n\n" + body
                    else:
                        answer_short = body
                    citations = [{
                        "source_id": src_why,
                        "display_citation": ch_why.get("display_citation"),
                        "chunk_id": ch_why.get("chunk_id"),
                    }]
                    # faq_id names the record whose text is shown, or nothing
                    # when that text is not an FAQ; it used to keep naming the
                    # record that was rejected.
                    faq_chunk_id = (ch_why.get("chunk_id") or None) if ch_why.get(
                        "doc_type") in ("dieselsubs_faq", "dieselsubs_shorts") else None
                    rebuilt = True
                    break
            if not rebuilt:
                return {
                    "answer_mode": "standard",
                    "answer_short": "I don't have that detail in the reference material I'm using.",
                    "partial_match": False,
                    "answer_deep": None,
                    "what_you_are_seeing": None,
                    "citations": [],
                    "followups": [
                        "Are you asking about a particular boat, or the Pacific submarine war generally?",
                        "Want to know how the submarine force changed after Pearl Harbor?",
                    ],
                    "refusal": {"is_refusal": True, "reason": "no_source"},
                }

    # Detect partial match:
    # 1. None of the subject query terms appear in the final answer, OR
    # 2. It was a quantity question ("how many X") but no sentence that
    #    contains the *counted noun* also contains a number/quantity word.
    NUMBER_WORDS = re.compile(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten"
        r"|eleven|twelve|dozen|several|numerous|multiple)\b", re.I
    )

    def answer_has_quantity_for_subject(text: str, count_subject: List[str]) -> bool:
        """True if any sentence contains both a count-subject term and a number."""
        if not count_subject:
            return bool(NUMBER_WORDS.search(text))
        for sent in split_sentences(text):
            sl = sent.lower()
            if any(w in sl for w in count_subject) and NUMBER_WORDS.search(sl):
                return True
        return False

    # Extract the noun being counted from the raw question:
    # e.g. "how many bunks are there" → ["bunks"]
    # Only grab the first 1-2 words after "how many" to avoid absorbing
    # location phrases like "in after torpedo room" as the subject.
    count_subject: List[str] = []
    qty_match = re.search(r"how\s+many\s+(\w+(?:\s+\w+)?)", question_text.lower())
    if qty_match:
        candidate_toks = [t for t in tokenize(qty_match.group(1)) if len(t) > 2]
        # Drop location/directional words that would pollute quantity checking
        LOCATION_WORDS = {"after", "forward", "room", "compartment", "area", "section"}
        count_subject = [t for t in candidate_toks if t not in LOCATION_WORDS]

    # Detect evaluative/superlative questions: "worst X", "best X", "hardest X", etc.
    # If the question asks for a judgment but the answer doesn't address it, flag partial.
    SUPERLATIVE_RE = re.compile(
        r"\b(worst|best|hardest|easiest|longest|shortest|hottest|coldest"
        r"|most\s+\w+|least\s+\w+|most|least|farthest|nearest|highest|lowest"
        r"|biggest|smallest|largest|toughest|roughest|worst.case)\b",
        re.I
    )
    superlatives_in_q = SUPERLATIVE_RE.findall(question_text.lower())
    answer_missing_superlative = bool(superlatives_in_q) and not any(
        s.strip() in answer_short.lower() for s in superlatives_in_q
    )

    partial_match = (
        (bool(want_terms_l) and not any(w in answer_short.lower() for w in want_terms_l))
        or (
            intent.get("wants_quantity")
            and not answer_has_quantity_for_subject(answer_short, count_subject or [w for w in want_terms_l if w not in {"many", "much", "count"}])
        )
        or answer_missing_superlative
    )

    # Any video belongs to the chunk that actually supplied the answer text, not
    # to hits[0] — the "why"-question rebuild above can cite a different chunk.
    video = None
    related_links: List[Dict[str, str]] = []
    if citations:
        cited_id = citations[0].get("chunk_id")
        for _, ch_video, _src_video in hits:
            if ch_video.get("chunk_id") == cited_id:
                video = _video_payload(_faq_video_source(ch_video))
                related_links = _related_links_payload(ch_video)
                break

    return {
        "answer_mode": "standard",
        "answer_short": answer_short,
        "partial_match": partial_match,
        "faq_id": faq_chunk_id,
        "video": video,
        "related_links": related_links,
        "answer_deep": None,
        "what_you_are_seeing": None,
        "citations": citations[:2],
        "followups": [
            "Want the quick version or the deeper docent version?",
            "Want me to point out what to look for in this compartment?"
        ],
        "refusal": {"is_refusal": False, "reason": None},
    }

def synthesize_openai_stub(
    question_text: str,
    hits: List[Hit],
    compartment_id: str,
    playhead_time_ms: int
) -> Dict[str, Any]:
    """
    Stub for later OpenAI API integration.
    Keeping this function in place now means you can “drop in” funding later
    without restructuring your app.

    For now, this clearly reports that LLM is disabled and falls back to extractive.
    """
    # If someone accidentally turned USE_LLM on without wiring credentials/code:
    # fall back safely.
    base = synthesize_extractive(question_text, hits)
    base["followups"] = [
        "LLM synthesis is not enabled in this demo build.",
        "Want the extractive answer (from sources) or a deeper docent version later?"
    ]
    return base


# ------------------------------------------------------------
# Admin: generated FAQ review / edit / accept
# ------------------------------------------------------------

_GENERATED_PREFIXES = {"der", "pam", "fix"}


def _draft_prefixes() -> set:
    """Chunk-id stems that mean "unreviewed draft".

    The static three, plus one per museum slug, so a boat's entries are drafts
    under its own prefix: USS Cod's slug is "cod", so cod_001 is a draft.
    Derived from museums.jsonl rather than hardcoded, because a hardcoded list
    silently stops covering the next museum somebody adds, and the failure
    looks like "accept refuses this id" long after the cause.

    Reading these is not the same as answering from them: _ANSWERABLE_FAQ_PREFIXES
    stays ("faq_", "fix_"), so a cod_ record reaches no visitor until a person
    accepts it and it is renamed.
    """
    prefixes = set(_GENERATED_PREFIXES)
    try:
        for m in _load_museums():
            slug = str(m.get("slug") or "").strip().lower()
            if slug:
                prefixes.add(slug)
    except Exception:
        # A museums file that will not load must not make acceptance impossible.
        pass
    return prefixes
_faq_write_lock = threading.Lock()
_category_write_lock = threading.Lock()
_videos_write_lock = threading.Lock()
_glossary_write_lock = threading.Lock()
_incidents_write_lock = threading.Lock()
_eternal_patrol_write_lock = threading.Lock()


def _normalize_faq_html(text: str) -> str:
    value = (text or "").replace("\r\n", "\n").strip()
    if not value:
        return ""
    if not re.search(r"</?[a-z][\s\S]*>|&(?:nbsp|amp|lt|gt|quot|#39);", value, re.I):
        return value

    value = re.sub(r'<span class="ql-ui"[^>]*></span>', "", value, flags=re.I)
    # Unwrap Word bookmark anchors like <a name="_Hlk...">text</a> (no href).
    # They carry no behavior but inherit the blue link color on the public page,
    # showing up as an "unfixable" blue paragraph. Keep the inner text, drop the tag.
    value = re.sub(r'<a\b(?![^>]*\bhref=)[^>]*>(.*?)</a>', r"\1", value, flags=re.I | re.S)
    value = re.sub(r'\sdata-row="\d+"', "", value, flags=re.I)
    value = re.sub(r'\sstyle="color:\s*black;?"', "", value, flags=re.I)
    value = re.sub(r'\sclass="ql-align-right"', ' style="text-align: right;"', value, flags=re.I)
    value = re.sub(r'\sclass="ql-align-center"', ' style="text-align: center;"', value, flags=re.I)
    value = re.sub(r'\sclass="ql-align-justify"', ' style="text-align: justify;"', value, flags=re.I)
    value = re.sub(
        r'\sclass="ql-indent-(\d+)"',
        lambda m: f' style="margin-left: {int(m.group(1)) * 3}em;"',
        value,
        flags=re.I,
    )

    def _normalize_list(match: re.Match[str]) -> str:
        body = match.group(1)
        list_tag = "ol"
        if re.search(r'<li\b[^>]*data-list="bullet"', body, re.I) and not re.search(r'<li\b[^>]*data-list="ordered"', body, re.I):
            list_tag = "ul"
        normalized_body = re.sub(r'\sdata-list="(?:bullet|ordered)"', "", body, flags=re.I)
        return f"<{list_tag}>{normalized_body}</{list_tag}>"

    def _normalize_unordered_list(match: re.Match[str]) -> str:
        normalized_body = re.sub(r'\sdata-list="(?:bullet|ordered)"', "", match.group(1), flags=re.I)
        return f"<ul>{normalized_body}</ul>"

    value = re.sub(r'<ol\b[^>]*>(.*?)</ol>', _normalize_list, value, flags=re.I | re.S)
    value = re.sub(r'<ul\b[^>]*>(.*?)</ul>', _normalize_unordered_list, value, flags=re.I | re.S)

    while re.match(r'^\s*<p><br></p>', value, flags=re.I):
        value = re.sub(r'^\s*<p><br></p>', "", value, count=1, flags=re.I)
    while re.search(r'<p><br></p>\s*$', value, flags=re.I):
        value = re.sub(r'<p><br></p>\s*$', "", value, count=1, flags=re.I)
    return value.strip()


def _save_faq_corpus() -> None:
    """Atomically rewrite the FAQ JSONL file from the in-memory FAQ_ALL list."""
    global FAQ
    tmp = FAQ_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in FAQ_ALL:
            entry["text"] = _normalize_faq_html(entry.get("text", ""))
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, FAQ_PATH)
    # accept_faq() renames a draft to faq_*, and /admin/faq creates new faq_
    # entries.  Rebuilding here is what makes either answerable straight away
    # instead of only after the next restart.
    FAQ = _retrievable_faq(FAQ_ALL)


def _faq_display_citation(title: str) -> str:
    """The Source line a visitor reads under an answer.

    Derived from the title on every save, because it was once stored and left
    alone: by 2 October 2026, 13 answerable records named a title they no
    longer had, 7 had none and showed their bare id, and 26 carried an older
    "DieselSubs FAQ" label.  A colon, not a dash: the site carries no em dashes.
    """
    return f"SubmarineDocent FAQ: {title}"


def _make_slug(title: str) -> str:
    s = title.lower()
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    s = re.sub(r"\s+", "-", s.strip())
    return s[:120]


def _save_categories_corpus() -> None:
    """Atomically rewrite the FAQ categories JSONL file from the in-memory category list."""
    tmp = CATEGORIES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in sorted(CATEGORIES, key=lambda e: (int(e.get("sort_order") or 0), (e.get("title") or "").lower())):
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, CATEGORIES_PATH)


_glossary_cache: list[dict[str, Any]] | None = None


def _glossary_sort_key(term: str) -> tuple[str, str]:
    normalized = unicodedata.normalize("NFKD", term or "")
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    return (ascii_value.casefold(), (term or "").casefold())


def _load_glossary() -> list[dict[str, Any]]:
    global _glossary_cache
    if _glossary_cache is not None:
        return _glossary_cache

    entries: list[dict[str, Any]] = []
    if os.path.exists(GLOSSARY_PATH):
        with open(GLOSSARY_PATH, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                entries.append({
                    "id": int(entry.get("id") or 0),
                    "term": str(entry.get("term") or "").strip(),
                    "definition": str(entry.get("definition") or "").strip(),
                })

    entries.sort(key=lambda entry: _glossary_sort_key(entry.get("term", "")))
    _glossary_cache = entries
    return entries


def _save_glossary() -> None:
    entries = _load_glossary()
    tmp_path = GLOSSARY_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp_path, GLOSSARY_PATH)


def _next_glossary_id(entries: list[dict[str, Any]]) -> int:
    max_id = 0
    for entry in entries:
        try:
            max_id = max(max_id, int(entry.get("id") or 0))
        except (TypeError, ValueError):
            continue
    return max_id + 1


def _assert_unique_glossary_term(entries: list[dict[str, Any]], term: str, ignore_id: int | None = None) -> None:
    normalized = term.casefold()
    for entry in entries:
        try:
            entry_id = int(entry.get("id") or 0)
        except (TypeError, ValueError):
            entry_id = 0
        if ignore_id is not None and entry_id == ignore_id:
            continue
        if str(entry.get("term") or "").strip().casefold() == normalized:
            raise HTTPException(status_code=409, detail="A glossary term with that name already exists")


def _apply_glossary_payload(target: dict[str, Any], payload: dict[str, Any]) -> None:
    term = (payload.get("term") or "").strip()
    if not term:
        raise HTTPException(status_code=400, detail="term is required")
    target["term"] = term
    target["definition"] = _normalize_faq_html(payload.get("definition") or "")


def _category_text(title: str, description: str) -> str:
    description = (description or "").strip()
    return f"{title}\n\n{description}" if description else title


def _find_category_entry(title: str) -> Optional[dict[str, Any]]:
    title = (title or "").strip()
    for entry in CATEGORIES:
        entry_title = (entry.get("title") or entry.get("name") or "").strip()
        if entry_title == title:
            return entry
    return None


def _next_category_id() -> int:
    existing_ids = [int(entry.get("category_id")) for entry in CATEGORIES if str(entry.get("category_id", "")).isdigit()]
    return max(existing_ids) + 1 if existing_ids else 1


def _materialize_category_record(record: dict[str, Any], sort_order: int) -> dict[str, Any]:
    title = (record.get("title") or "").strip()
    if not title:
        raise ValueError("Category title is required")

    description = (record.get("description") or "").strip()
    slug = record.get("slug") or _make_slug(title)
    entry = _find_category_entry(title)
    if entry is None:
        category_id = record.get("category_id")
        if not str(category_id or "").isdigit():
            category_id = _next_category_id()
        entry = {
            "chunk_id": record.get("chunk_id") or f"faq_category_{category_id}",
            "doc_type": "dieselsubs_faq_category",
            "source": record.get("source") or "manual_editor",
            "category_id": category_id,
            "title": title,
            "slug": slug,
            "description": description,
            "text": _category_text(title, description),
            "sort_order": sort_order,
            "era": record.get("era") or "ww2",
            "platform": record.get("platform") or ["us_diesel_electric_submarines"],
            "display_citation": record.get("display_citation") or f"SubmarineDocent FAQ Category — {title}",
        }
        CATEGORIES.append(entry)
        return entry

    entry["title"] = title
    entry["slug"] = slug
    entry["description"] = description
    entry["text"] = _category_text(title, description)
    entry["sort_order"] = sort_order
    entry["display_citation"] = f"SubmarineDocent FAQ Category — {title}"
    entry.setdefault("doc_type", "dieselsubs_faq_category")
    entry.setdefault("source", "manual_editor")
    entry.setdefault("era", "ww2")
    entry.setdefault("platform", ["us_diesel_electric_submarines"])
    if not str(entry.get("category_id", "")).isdigit():
        entry["category_id"] = _next_category_id()
    if not entry.get("chunk_id"):
        entry["chunk_id"] = f"faq_category_{entry['category_id']}"
    return entry


def _normalize_category_sort_orders() -> None:
    records = _get_category_records()
    for index, record in enumerate(records):
        _materialize_category_record(record, index * 10)
    _save_categories_corpus()


def _get_category_records() -> list[dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    max_sort_order = 0

    for entry in CATEGORIES:
        title = (entry.get("title") or entry.get("name") or "").strip()
        if not title:
            continue
        sort_order = int(entry.get("sort_order") or 0)
        max_sort_order = max(max_sort_order, sort_order)
        records[title] = {
            "chunk_id": entry.get("chunk_id") or f"faq_category_{entry.get('category_id', _make_slug(title))}",
            "category_id": entry.get("category_id"),
            "title": title,
            "slug": entry.get("slug") or _make_slug(title),
            "description": entry.get("description") or "",
            "sort_order": sort_order,
        }

    extra_sort_order = max_sort_order + 10
    for entry in FAQ_ALL:
        title = (entry.get("category") or "").strip()
        if not title or title in records:
            continue
        records[title] = {
            "chunk_id": f"faq_category_{_make_slug(title)}",
            "category_id": None,
            "title": title,
            "slug": _make_slug(title),
            "description": "",
            "sort_order": extra_sort_order,
        }
        extra_sort_order += 10

    return sorted(records.values(), key=lambda e: (int(e.get("sort_order") or 0), e.get("title", "").lower()))


# A write may only use a value the corpus already knows.  These were silently
# accepted until 2026-09-22: eleven of the first twenty USS Cod records named a
# category that does not exist, always by dropping the spaces from "U. S.", and
# every one of them named a doc_type, authority_level and platform the corpus
# has never used.  Nothing rejected any of it.  A bad category was worse than a
# dangling reference, because _ensure_category_exists() created it: the corpus
# would have grown a second, near-identical category and the dashboard would
# have shown both.
_FAQ_FIELD_VOCABULARY: Dict[str, set] = {
    "doc_type": {"dieselsubs_faq"},
    "authority_level": {"reference_faq"},
    # cold_war (19 Oct 2026): first-hand stories in "Stories and More" from
    # after 1945, such as a nonqual's Christmas Eve on USS Tusk in 1968.  The
    # year belongs in the title; the era is a fixed vocabulary, not free text.
    "era": {"ww2", "cold_war"},
}


def _known_category_titles() -> List[str]:
    return sorted(
        t for t in (
            (entry.get("title") or entry.get("name") or "").strip()
            for entry in CATEGORIES
        ) if t
    )


def _validate_faq_write(body: Dict[str, Any]) -> None:
    """Reject a value outside the corpus vocabulary, naming what is allowed.

    Only fields actually present are checked, so a partial update stays
    partial.  An empty value is allowed: seven fix_ records carry no category
    and editing one must not force a value on it.
    """
    if not isinstance(body, dict):
        return

    for field, allowed in _FAQ_FIELD_VOCABULARY.items():
        if field not in body:
            continue
        value = str(body.get(field) or "").strip()
        if value and value not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"{field} must be one of: {', '.join(sorted(allowed))}. Got {value!r}.",
            )

    if "category" in body:
        category = str(body.get("category") or "").strip()
        if category and category not in _known_category_titles():
            raise HTTPException(
                status_code=400,
                detail=(
                    f"category {category!r} is not defined. Valid categories: "
                    + "; ".join(_known_category_titles())
                    + ". Create a category through /admin/faq-categories first."
                ),
            )

    # Same rule as category: an unknown hull number is refused, never created,
    # so a typo cannot start a one-record boat section.
    if "boat" in body:
        boat = str(body.get("boat") or "").strip()
        if boat and boat not in BOATS:
            raise HTTPException(
                status_code=400,
                detail=f"boat must be a hull number in corpora/boats.jsonl, e.g. SS-383. Got {boat!r}.",
            )


@app.get("/admin/generated-faqs")
def get_generated_faqs():
    """Return all der_, pam_, fix_ entries for the review tool."""
    return [e for e in FAQ_ALL if e.get("chunk_id", "").split("_")[0] in _draft_prefixes()]


@app.get("/admin/faqs")
def get_all_faqs():
    """Return all FAQ entries for the editor tool."""
    # video_* and related_links are included so an editor can show what a record
    # actually carries.  Without them a curator has no way to see -- let alone
    # remove -- a video attached to an answer, which is the one thing a rights
    # holder may ask for at any time.
    return [
        {
            "chunk_id": e.get("chunk_id", ""),
            "title": e.get("title", ""),
            "text": e.get("text", ""),
            "category": e.get("category", ""),
            # The editor pre-selects the record's boat from this list and sends
            # it back on every save; without it, saving cleared the tag.
            "boat": e.get("boat", ""),
            "display_order": e.get("display_order"),
            "video_id": e.get("video_id", ""),
            "video_url": e.get("video_url", ""),
            "video_start": e.get("video_start"),
            "video_caption": e.get("video_caption", ""),
            "video_credit": e.get("video_credit", ""),
            "video_credit_url": e.get("video_credit_url", ""),
            "related_links": e.get("related_links") or [],
            "phrasings": e.get("phrasings") or [],
            "credit": e.get("credit", ""),
        }
        for e in FAQ_ALL
    ]


@app.get("/api/faq-categories")
def get_faq_categories():
    """Return FAQ categories in configured display order."""
    return _get_category_records()


@app.post("/admin/faq-categories")
async def create_faq_category(request: Request):
    payload = await request.json()
    title = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Category title is required")

    if any(record.get("title", "").strip().lower() == title.lower() for record in _get_category_records()):
        raise HTTPException(status_code=409, detail="A category with that title already exists")

    existing_orders = [int(entry.get("sort_order") or 0) for entry in CATEGORIES]
    next_order = max(existing_orders) + 10 if existing_orders else len(_get_category_records()) * 10
    _materialize_category_record({"title": title, "description": payload.get("description") or ""}, next_order)
    _normalize_category_sort_orders()
    return _get_category_records()


@app.post("/admin/faq-categories/reorder")
async def reorder_faq_category(request: Request):
    payload = await request.json()
    records = _get_category_records()
    ordered_titles = payload.get("ordered_titles")

    if isinstance(ordered_titles, list):
        normalized_titles = [(title or "").strip() for title in ordered_titles]
        existing_titles = [record.get("title") for record in records]
        if sorted(normalized_titles) != sorted(existing_titles):
            raise HTTPException(status_code=400, detail="ordered_titles must contain every category exactly once")
        records_by_title = {record.get("title"): record for record in records}
        records = [records_by_title[title] for title in normalized_titles]
    else:
        title = (payload.get("title") or "").strip()
        direction = (payload.get("direction") or "").strip().lower()
        if not title or direction not in {"up", "down"}:
            raise HTTPException(status_code=400, detail="Provide ordered_titles or title and direction")

        index = next((i for i, record in enumerate(records) if record.get("title") == title), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Category not found")

        target_index = index - 1 if direction == "up" else index + 1
        if target_index < 0 or target_index >= len(records):
            return records

        records[index], records[target_index] = records[target_index], records[index]

    for order, record in enumerate(records):
        _materialize_category_record(record, order * 10)
    _save_categories_corpus()
    return _get_category_records()


@app.put("/admin/faq-categories/rename")
async def rename_faq_category(request: Request):
    payload = await request.json()
    old_title = (payload.get("old_title") or "").strip()
    new_title = (payload.get("new_title") or "").strip()
    if not old_title or not new_title:
        raise HTTPException(status_code=400, detail="old_title and new_title are required")

    if old_title == new_title:
        return _get_category_records()

    records = _get_category_records()
    existing = next((record for record in records if record.get("title") == old_title), None)
    if existing is None:
        raise HTTPException(status_code=404, detail="Category not found")

    if any(record.get("title", "").strip().lower() == new_title.lower() and record.get("title") != old_title for record in records):
        raise HTTPException(status_code=409, detail="A category with that title already exists")

    updated_any_faq = False
    for entry in FAQ_ALL:
        if (entry.get("category") or "").strip() == old_title:
            entry["category"] = new_title
            updated_any_faq = True

    entry = _find_category_entry(old_title)
    if entry is None:
        entry = _materialize_category_record(existing, int(existing.get("sort_order") or 0))

    entry["title"] = new_title
    entry["slug"] = _make_slug(new_title)
    entry["description"] = existing.get("description") or entry.get("description") or ""
    entry["text"] = _category_text(new_title, entry.get("description") or "")
    entry["display_citation"] = f"SubmarineDocent FAQ Category — {new_title}"

    if updated_any_faq:
        _save_faq_corpus()
    _normalize_category_sort_orders()
    return _get_category_records()


@app.delete("/admin/faq-categories")
async def delete_faq_category(request: Request):
    payload = await request.json()
    title = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Category title is required")

    original_len = len(CATEGORIES)
    CATEGORIES[:] = [entry for entry in CATEGORIES if (entry.get("title") or entry.get("name") or "").strip() != title]
    found = len(CATEGORIES) < original_len

    updated_any_faq = False
    for entry in FAQ_ALL:
        if (entry.get("category") or "").strip() == title:
            entry["category"] = ""
            updated_any_faq = True

    if not found and not updated_any_faq:
        raise HTTPException(status_code=404, detail="Category not found")

    if updated_any_faq:
        _save_faq_corpus()
    _normalize_category_sort_orders()
    return _get_category_records()


@app.get("/api/glossary")
def get_public_glossary():
    entries = list(_load_glossary())
    entries.sort(key=lambda entry: _glossary_sort_key(entry.get("term", "")))
    return entries


@app.get("/admin/glossary")
def get_admin_glossary():
    entries = list(_load_glossary())
    entries.sort(key=lambda entry: _glossary_sort_key(entry.get("term", "")))
    return entries


@app.post("/admin/glossary")
async def create_admin_glossary(request: Request):
    payload = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    if not isinstance(payload, dict):
        payload = {}

    entries = _load_glossary()
    new_entry = {
        "id": _next_glossary_id(entries),
        "term": "",
        "definition": "",
    }
    _apply_glossary_payload(new_entry, payload)

    with _glossary_write_lock:
        _assert_unique_glossary_term(entries, new_entry["term"])
        entries.append(new_entry)
        entries.sort(key=lambda entry: _glossary_sort_key(entry.get("term", "")))
        _save_glossary()

    return {"status": "created", "entry": new_entry}


@app.put("/admin/glossary/{entry_id}")
async def update_admin_glossary(entry_id: int, request: Request):
    payload = await request.json()
    entries = _load_glossary()
    target = next((entry for entry in entries if int(entry.get("id") or 0) == entry_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Glossary entry not found")

    with _glossary_write_lock:
        _apply_glossary_payload(target, payload)
        _assert_unique_glossary_term(entries, target["term"], ignore_id=entry_id)
        entries.sort(key=lambda entry: _glossary_sort_key(entry.get("term", "")))
        _save_glossary()

    return {"status": "updated", "entry": target}


@app.delete("/admin/glossary/{entry_id}")
def delete_admin_glossary(entry_id: int):
    entries = _load_glossary()
    target = next((entry for entry in entries if int(entry.get("id") or 0) == entry_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Glossary entry not found")

    with _glossary_write_lock:
        entries[:] = [entry for entry in entries if int(entry.get("id") or 0) != entry_id]
        _save_glossary()

    return {"status": "deleted", "entry_id": entry_id}


@app.get("/admin/incidents")
def get_admin_incidents():
    incidents = list(_load_incidents())
    incidents.sort(key=_incident_sort_key)
    return incidents


@app.post("/admin/incidents")
async def create_admin_incident(request: Request):
    payload = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    if not isinstance(payload, dict):
        payload = {}

    incidents = _load_incidents()
    new_incident = {
        "id": _next_incident_id(incidents),
        "date": "",
        "date_sort": "",
        "submarine_name": "",
        "hull_number": "",
        "incident_type": "",
        "description": "",
        "casualties": "",
        "status": "",
        "era": "",
        "notes": "",
    }
    _apply_incident_payload(new_incident, payload)

    with _incidents_write_lock:
        incidents.append(new_incident)
        incidents.sort(key=_incident_sort_key)
        _save_incidents()

    return {"status": "created", "incident": new_incident}


@app.put("/admin/incidents/{incident_id}")
async def update_admin_incident(incident_id: int, request: Request):
    payload = await request.json()
    incidents = _load_incidents()
    target = next((incident for incident in incidents if int(incident.get("id") or 0) == incident_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    with _incidents_write_lock:
        _apply_incident_payload(target, payload)
        incidents.sort(key=_incident_sort_key)
        _save_incidents()

    return {"status": "updated", "incident": target}


@app.delete("/admin/incidents/{incident_id}")
def delete_admin_incident(incident_id: int):
    incidents = _load_incidents()
    target = next((incident for incident in incidents if int(incident.get("id") or 0) == incident_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    with _incidents_write_lock:
        incidents[:] = [incident for incident in incidents if int(incident.get("id") or 0) != incident_id]
        _save_incidents()

    return {"status": "deleted", "incident_id": incident_id}


# ── Eternal Patrol ────────────────────────────────────────────────────────────

# Lost boats are edited on the live site, so they live on the persistent disk
# like the FAQs: the bundled corpora/eternal_patrol.jsonl seeds /data once and a
# deploy never overwrites it.  Until 30 October 2026 this read the bundled copy,
# so every deploy would have erased edits made on the live site.  The usual
# consequence follows: editing the committed file no longer changes production.
_ETERNAL_PATROL_PATH = _editable_corpus_path("eternal_patrol.jsonl")
_eternal_patrol_cache: list | None = None

# Uploaded photos go to the disk as well.  Records keep their images/extracted/
# paths; that URL looks on the disk first and then in the bundled
# web/images/extracted, so the photos in git need no copying and a photo
# replaced on the live site under the same name is the one served.
_ETERNAL_PATROL_UPLOAD_DIR = (
    os.path.join(_RENDER_DATA_DIR, "eternal_patrol_images")
    if _persistent_disk_available else ETERNAL_PATROL_IMAGE_DIR
)


def _lost_boat_image_files(upload_dir: str, bundled_dir: str) -> StaticFiles:
    files = StaticFiles(directory=upload_dir)
    # Starlette (pinned) serves the first directory in this list holding the file.
    files.all_directories = [upload_dir, bundled_dir]
    return files


if _persistent_disk_available and os.path.isdir(ETERNAL_PATROL_IMAGE_DIR):
    from starlette.routing import Mount

    os.makedirs(_ETERNAL_PATROL_UPLOAD_DIR, exist_ok=True)
    # Ahead of the /web mount, which would otherwise answer these URLs first.
    _web_mount_index = next(
        (i for i, r in enumerate(app.router.routes) if getattr(r, "name", None) == "web"),
        len(app.router.routes),
    )
    app.router.routes.insert(_web_mount_index, Mount(
        "/web/images/extracted",
        app=_lost_boat_image_files(_ETERNAL_PATROL_UPLOAD_DIR, ETERNAL_PATROL_IMAGE_DIR),
        name="lost_boat_images",
    ))


def _boat_number_sort_key(value: str) -> tuple[int, str]:
    raw = (value or "").strip().upper()
    match = re.search(r"(\d+)", raw)
    if match:
        return (int(match.group(1)), raw)
    return (10**9, raw)


def _slugify_filename_part(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_value).strip("_")
    return slug or "boat"


def _safe_image_extension(filename: str, content_type: str | None) -> str:
    extension = os.path.splitext(filename or "")[1].lower()
    allowed = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    if extension in allowed:
        return ".jpg" if extension == ".jpeg" else extension
    by_content_type = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    guessed = by_content_type.get((content_type or "").lower())
    if guessed:
        return guessed
    raise HTTPException(status_code=400, detail="Unsupported image type")


def _build_eternal_patrol_image_name(boat: dict[str, Any], field_name: str, extension: str) -> str:
    designation = _slugify_filename_part(boat.get("designation") or boat.get("boat_number") or boat.get("name") or "boat")
    suffix_map = {
        "photo_boat": "boat",
        "photo_captain": "captain",
        "image1": "extra1",
        "image2": "extra2",
        "image3": "extra3",
        "image4": "extra4",
    }
    suffix = suffix_map.get(field_name)
    if not suffix:
        raise HTTPException(status_code=400, detail="Unsupported image field")
    return f"{designation}_{suffix}{extension}"


def _next_eternal_patrol_id(boats: list[dict[str, Any]]) -> int:
    max_id = 0
    for boat in boats:
        try:
            max_id = max(max_id, int(boat.get("id") or 0))
        except (TypeError, ValueError):
            continue
    return max_id + 1


def _derive_eternal_patrol_era(boat: dict[str, Any]) -> str:
    raw_sort = str(boat.get("date_lost_sort") or "").strip()
    raw_date = str(boat.get("date_lost") or "").strip()
    year_match = re.search(r"(\d{4})", raw_sort) or re.search(r"(\d{4})", raw_date)
    if not year_match:
        return str(boat.get("era") or "unknown").strip() or "unknown"

    year = int(year_match.group(1))
    if year < 1941:
        return "pre-wwii"
    if year <= 1945:
        return "wwii"
    return "post-wwii"


def _apply_eternal_patrol_payload(target: dict[str, Any], payload: dict[str, Any]) -> None:
    allowed_fields = {
        "boat_number",
        "name",
        "designation",
        "date_lost",
        "date_lost_sort",
        "fatalities_num",
        "fatalities_text",
        "last_captain",
        "location",
        "cause",
        "construction",
        "prior_history",
        "loss_narrative",
        "photo_boat",
        "photo_captain",
        "image1",
        "image1_subtitle",
        "image2",
        "image2_subtitle",
        "image3",
        "image3_subtitle",
        "image4",
        "image4_subtitle",
    }

    for field in allowed_fields:
        if field not in payload:
            continue
        value = payload.get(field)
        if field == "fatalities_num":
            if value in (None, ""):
                target[field] = None
            else:
                try:
                    target[field] = int(value)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="fatalities_num must be an integer")
        else:
            target[field] = (value or "").strip() if isinstance(value, str) else value

    target["era"] = _derive_eternal_patrol_era(target)


def _save_eternal_patrol() -> None:
    boats = _load_eternal_patrol()
    tmp = _ETERNAL_PATROL_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in boats:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, _ETERNAL_PATROL_PATH)

def _load_eternal_patrol() -> list:
    global _eternal_patrol_cache
    if _eternal_patrol_cache is not None:
        return _eternal_patrol_cache
    boats = []
    if os.path.exists(_ETERNAL_PATROL_PATH):
        with open(_ETERNAL_PATROL_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        boat = json.loads(line)
                        boat["era"] = _derive_eternal_patrol_era(boat)
                        boats.append(boat)
                    except json.JSONDecodeError:
                        pass
    boats.sort(key=lambda b: b.get("date_lost", ""))
    _eternal_patrol_cache = boats
    return boats


@app.get("/api/eternal-patrol")
def eternal_patrol():
    """Return all submarines on eternal patrol."""
    return _load_eternal_patrol()


@app.get("/admin/eternal-patrol")
def get_admin_eternal_patrol():
    boats = list(_load_eternal_patrol())
    boats.sort(key=lambda boat: _boat_number_sort_key(boat.get("boat_number", "")))
    return boats


@app.post("/admin/eternal-patrol")
async def create_admin_eternal_patrol(request: Request):
    payload = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    if not isinstance(payload, dict):
        payload = {}
    boats = _load_eternal_patrol()
    new_boat = {
        "id": _next_eternal_patrol_id(boats),
        "boat_number": "",
        "name": "",
        "designation": "",
        "date_lost": "",
        "date_lost_sort": "",
        "fatalities_num": None,
        "fatalities_text": "",
        "last_captain": "",
        "location": "",
        "cause": "",
        "construction": "",
        "prior_history": "",
        "loss_narrative": "",
        "photo_boat": None,
        "photo_captain": None,
        "era": "unknown",
        "image1": None,
        "image1_subtitle": None,
        "image2": None,
        "image2_subtitle": None,
        "image3": None,
        "image3_subtitle": None,
        "image4": None,
        "image4_subtitle": None,
    }
    _apply_eternal_patrol_payload(new_boat, payload)

    with _eternal_patrol_write_lock:
        boats.append(new_boat)
        _save_eternal_patrol()

    return {"status": "created", "boat": new_boat}


@app.put("/admin/eternal-patrol/{boat_id}")
async def update_admin_eternal_patrol(boat_id: int, request: Request):
    payload = await request.json()
    boats = _load_eternal_patrol()
    target = next((boat for boat in boats if int(boat.get("id") or 0) == boat_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Boat not found")

    with _eternal_patrol_write_lock:
        _apply_eternal_patrol_payload(target, payload)
        _save_eternal_patrol()

    return {"status": "updated", "boat": target}


@app.delete("/admin/eternal-patrol/{boat_id}")
def delete_admin_eternal_patrol(boat_id: int):
    boats = _load_eternal_patrol()
    target = next((boat for boat in boats if int(boat.get("id") or 0) == boat_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Boat not found")

    with _eternal_patrol_write_lock:
        boats[:] = [boat for boat in boats if int(boat.get("id") or 0) != boat_id]
        _save_eternal_patrol()

    return {"status": "deleted", "boat_id": boat_id}


@app.post("/admin/eternal-patrol/{boat_id}/upload-image")
async def upload_admin_eternal_patrol_image(
    boat_id: int,
    field_name: str = Form(...),
    image: UploadFile = File(...),
):
    allowed_fields = {"photo_boat", "photo_captain", "image1", "image2", "image3", "image4"}
    if field_name not in allowed_fields:
        raise HTTPException(status_code=400, detail="Unsupported image field")
    if not image.filename:
        raise HTTPException(status_code=400, detail="Image filename is required")

    boats = _load_eternal_patrol()
    target = next((boat for boat in boats if int(boat.get("id") or 0) == boat_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Boat not found")

    extension = _safe_image_extension(image.filename, image.content_type)
    os.makedirs(_ETERNAL_PATROL_UPLOAD_DIR, exist_ok=True)
    filename = _build_eternal_patrol_image_name(target, field_name, extension)
    # Never write over a file that exists.  A photo moved to another slot keeps
    # its file name, so the name this slot uploads under can belong to a photo
    # shown elsewhere; and a photo removed from this slot stays on the disk
    # under that name.  Writing over it also left the address unchanged, so the
    # editor kept showing the picture the browser already held for it (O-9,
    # 3 November 2026).
    in_use = {target.get(f) for f in allowed_fields if f != field_name}
    stem, ext = os.path.splitext(filename)
    n = 2
    while (f"images/extracted/{filename}" in in_use
           or os.path.exists(os.path.join(_ETERNAL_PATROL_UPLOAD_DIR, filename))
           or os.path.exists(os.path.join(ETERNAL_PATROL_IMAGE_DIR, filename))):
        filename = f"{stem}_{n}{ext}"
        n += 1
    destination = os.path.join(_ETERNAL_PATROL_UPLOAD_DIR, filename)

    try:
        with open(destination, "wb") as output_file:
            shutil.copyfileobj(image.file, output_file)
    finally:
        await image.close()

    relative_path = f"images/extracted/{filename}"
    with _eternal_patrol_write_lock:
        target[field_name] = relative_path
        _save_eternal_patrol()

    return {"status": "uploaded", "field_name": field_name, "path": relative_path, "boat": target}


def _boats_named(question_text: str) -> set:
    """Hull numbers of boats with records that the question names.

    By the boat's name ("Pampanito", "USS Cod") or by hull number written with
    its SS prefix ("SS-383"); a bare number is not taken as a hull, so "191
    men" does not mean Sculpin.  Only boats that have records count, so naming
    a boat the corpus says nothing about changes nothing.
    """
    raw = (question_text or "").lower()
    tokens = set(tokenize(question_text or ""))
    with_records = {str(c.get("boat") or "").strip() for c in FAQ if c.get("boat")}
    named = set()
    for hull in with_records:
        b = BOATS.get(hull) or {}
        name = re.sub(r"^uss\s+", "", str(b.get("name") or "").lower()).strip()
        name_tokens = tokenize(name)
        if name_tokens and all(t in tokens for t in name_tokens):
            named.add(hull)
            continue
        digits = re.sub(r"\D", "", hull)
        if digits and re.search(r"\bss[\s-]?" + digits + r"\b", raw):
            named.add(hull)
    return named


def _boat_display_name(hull: Any) -> str:
    """ "USS Cod (SS-224)" for a known hull number, "" otherwise."""
    hull = str(hull or "").strip()
    b = BOATS.get(hull)
    return f"{b.get('name')} ({hull})" if b else ""


@app.get("/api/boats")
def public_boats():
    """Every boat a record may be about, for pickers and the By boat list."""
    return [
        {"hull": h, "name": b.get("name", ""), "display_name": _boat_display_name(h),
         # Pages about the boat, shown in its By boat section.  A boat with a
         # link is listed even before any record carries it, so the page it
         # links to always has a way in.
         "links": [l for l in (b.get("links") or []) if str(l.get("url") or "").startswith("/")]}
        for h, b in BOATS.items()
    ]


@app.get("/api/faqs")
def public_faqs(museum_id: str = "", boat: str = ""):
    """Published faq_ entries grouped by category, for the public FAQ page.

    ``museum_id`` narrows the result to records scoped to one boat, which is
    what a museum page needs: twenty records rather than the whole corpus, and
    no filtering in the browser over a payload it would have to download first.
    Each entry carries its own museum_id so a client can tell scoped records
    from shared ones.
    """
    wanted_museum = str(museum_id or "").strip()
    wanted_boat = str(boat or "").strip()
    from collections import defaultdict

    # The video library, read once per request and only if a record links to it.
    _library: List[Dict[str, Dict[str, Any]]] = []

    def library() -> Dict[str, Dict[str, Any]]:
        if not _library:
            _library.append({str(v.get("id") or ""): v for v in _load_videos_raw()})
        return _library[0]

    def _display_order_key(entry: dict[str, Any]) -> tuple[int, int | str]:
        raw_order = entry.get("display_order")
        try:
            return (0, int(raw_order))
        except (TypeError, ValueError):
            return (1, entry.get("id", ""))

    groups: dict[str, list] = defaultdict(list)
    for e in FAQ:
        if not e.get("chunk_id", "").startswith("faq_"):
            continue
        if wanted_museum and str(e.get("museum_id") or "").strip() != wanted_museum:
            continue
        if wanted_boat and str(e.get("boat") or "").strip() != wanted_boat:
            continue
        title = e.get("title", "")
        # The stored ``text`` field holds the answer HTML only; the question is
        # kept separately in ``title``. Earlier code split ``text`` on the first
        # blank line and served only the part after it, on the assumption that
        # ``text`` was formatted "question\n\nanswer". Rich-editor / Word-pasted
        # answers legitimately contain blank lines, so that split silently
        # discarded the beginning of those answers for visitors (while the editor,
        # which reads the raw field, still showed them in full). Serve the whole
        # normalized answer.
        answer = _normalize_faq_html(e.get("text", ""))
        cat = e.get("category") or "General"
        groups[cat].append(
            {
                "id": e["chunk_id"],
                "title": title,
                "answer": answer,
                "video": _video_payload(_faq_video_source(e, library())),
                "related_links": _related_links_payload(e),
                "display_order": e.get("display_order"),
                "museum_id": str(e.get("museum_id") or "").strip(),
                "boat": str(e.get("boat") or "").strip(),
                "boat_name": _boat_display_name(e.get("boat")),
                "credit": str(e.get("credit") or ""),
            }
        )
    for cat, faqs in groups.items():
        groups[cat] = sorted(faqs, key=_display_order_key)
    ordered_categories = [entry["title"] for entry in _get_category_records() if entry.get("title") in groups]
    unordered_categories = sorted(cat for cat in groups.keys() if cat not in set(ordered_categories))
    return [{"category": cat, "faqs": groups[cat]} for cat in [*ordered_categories, *unordered_categories]]


# ── Videos storage ───────────────────────────────────────────────────────────
# Deliberately uncached: the file is small, and reading it per request means an
# edit through the admin screens shows on the public page immediately without a
# restart, which is how a curator expects a save to behave.
VIDEO_EDITABLE_FIELDS = (
    "title", "video_url", "video_start", "description",
    "video_credit", "video_credit_url", "channel_name", "channel_url", "thumbnail_url", "category", "tags",
    # Running time as text ("26:00", "1:25:00"), shown beside the channel name
    # so a visitor can tell a four-minute clip from a full documentary before
    # pressing play. Hand-entered; the page never derives it from the player.
    "duration",
    # Who it belongs to and what was agreed. See "Content rights" above.
    "museum_id", "rights_status", "rights_note", "rights_expires",
    # Notes for whoever maintains the catalogue, never rendered: /api/videos
    # builds its payload field by field and does not include this one.
    # rights_note is the public statement of why we may show a video, so
    # anything that is not a term of the permission belongs here instead.
    "curator_note",
)
# Bucket for records with no category, matching what the FAQ grouping uses.
VIDEO_DEFAULT_CATEGORY = "General"


_DURATION_RE = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\s*$")


def _normalize_duration(raw: Any) -> str:
    """Return a duration as "m:ss" or "h:mm:ss", or "" if it can't be read.

    Accepts what a curator is likely to paste: "26:00", "1:25:00", "4:39",
    a bare number of seconds ("1560"), or "26m" / "1h25m". Anything else
    becomes "" rather than an error, so a typo hides the badge instead of
    blocking the save.
    """
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    seconds: int | None = None
    m = _DURATION_RE.match(text)
    if m:
        h = int(m.group(1) or 0)
        seconds = h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    elif text.isdigit():
        seconds = int(text)
    else:
        m2 = re.match(r"^(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?$", text)
        if m2 and any(m2.groups()):
            seconds = int(m2.group(1) or 0) * 3600 + int(m2.group(2) or 0) * 60 + int(m2.group(3) or 0)
    if seconds is None or seconds <= 0:
        return ""
    h, rem = divmod(seconds, 3600)
    mnt, sec = divmod(rem, 60)
    return f"{h}:{mnt:02d}:{sec:02d}" if h else f"{mnt}:{sec:02d}"


def _video_categories(entry: Dict[str, Any]) -> List[str]:
    """Return normalized category names for one video record.

    Supports legacy single-category strings, comma/semicolon/newline-separated
    lists from the editor, and hand-edited JSON arrays in videos.jsonl.
    """
    raw = entry.get("category")
    if isinstance(raw, list):
        parts = raw
    else:
        parts = re.split(r"[,;\n]", str(raw or ""))

    out: List[str] = []
    seen: set[str] = set()
    for part in parts:
        name = str(part or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)

    return out or [VIDEO_DEFAULT_CATEGORY]


def _load_videos_raw() -> List[Dict[str, Any]]:
    entries = load_jsonl(VIDEOS_PATH)

    # Production self-heal: if the persistent copy lost descriptions, restore
    # only the missing description fields from the bundled corpus by matching id.
    # This preserves live edits while repairing blank-description regressions.
    if _persistent_disk_available and os.path.abspath(VIDEOS_PATH) == os.path.abspath(os.path.join(_RENDER_DATA_DIR, "videos.jsonl")):
        bundled = load_jsonl(os.path.join(CORPORA_DIR, "videos.jsonl"))
        if bundled:
            if not entries:
                _save_videos(bundled)
                return bundled

            desc_by_id: Dict[str, str] = {}
            desc_by_url: Dict[str, str] = {}
            desc_by_title: Dict[str, str] = {}
            for row in bundled:
                video_id = str(row.get("id") or "").strip()
                video_url = str(row.get("video_url") or "").strip()
                title = str(row.get("title") or "").strip().casefold()
                description = str(row.get("description") or "").strip()
                if video_id and description and video_id not in desc_by_id:
                    desc_by_id[video_id] = description
                if video_url and description and video_url not in desc_by_url:
                    desc_by_url[video_url] = description
                if title and description and title not in desc_by_title:
                    desc_by_title[title] = description

            changed = 0
            for row in entries:
                video_id = str(row.get("id") or "").strip()
                video_url = str(row.get("video_url") or "").strip()
                title = str(row.get("title") or "").strip().casefold()
                if not video_id:
                    video_id = ""
                current = str(row.get("description") or "").strip()
                fallback = (
                    desc_by_id.get(video_id, "")
                    or desc_by_url.get(video_url, "")
                    or desc_by_title.get(title, "")
                )
                if not current and fallback:
                    row["description"] = fallback
                    changed += 1

            if changed:
                _save_videos(entries)
                print(f"✅ Backfilled missing descriptions for {changed} videos from bundled corpus")

    return entries


async def _youtube_metadata(video_url: str) -> Dict[str, str]:
    """Best-effort metadata pull for a YouTube URL.

    Uses oEmbed for title/thumbnail and falls back to parsing the watch page for
    a fuller description when available.
    """
    raw_url = (video_url or "").strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="video_url is required")
    if not _SAFE_LINK_SCHEME_RE.match(raw_url):
        raise HTTPException(status_code=400, detail="video_url must start with http:// or https://")
    if not _YT_ID_RE.search(raw_url):
        raise HTTPException(status_code=400, detail="Only YouTube URLs are supported")

    title = ""
    description = ""
    thumbnail_url = ""
    channel_name = ""
    channel_url = ""

    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        try:
            oembed = await client.get(
                "https://www.youtube.com/oembed",
                params={"url": raw_url, "format": "json"},
            )
            if oembed.is_success:
                payload = oembed.json()
                title = str(payload.get("title") or "").strip()
                thumbnail_url = str(payload.get("thumbnail_url") or "").strip()
                channel_name = str(payload.get("author_name") or "").strip()
                channel_url = str(payload.get("author_url") or "").strip()
        except Exception:
            # Keep going; watch-page parsing can still succeed.
            pass

        try:
            watch_resp = await client.get(raw_url)
            if watch_resp.is_success:
                body = watch_resp.text
                # Player response typically includes the cleanest long form text.
                match = re.search(r'"shortDescription":"((?:\\.|[^"\\])*)"', body)
                if match:
                    try:
                        description = json.loads(f'"{match.group(1)}"').strip()
                    except Exception:
                        description = ""
                if not description:
                    meta_match = re.search(
                        r'<meta\s+name="description"\s+content="([^"]+)"',
                        body,
                        flags=re.IGNORECASE,
                    )
                    if meta_match:
                        description = html.unescape(meta_match.group(1)).strip()
        except Exception:
            pass

    if not title and not description:
        raise HTTPException(status_code=502, detail="Unable to fetch metadata from YouTube for this URL")

    return {
        "title": title,
        "description": description,
        "thumbnail_url": thumbnail_url,
        "channel_name": channel_name,
        "channel_url": channel_url,
    }


_ENRICHABLE_VIDEO_FIELDS = ("title", "description", "thumbnail_url",
                            "channel_name", "channel_url")


async def _enrich_video_payload_from_youtube(
    payload: Dict[str, Any],
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Best-effort server-side metadata fill for admin video writes.

    The editor tries to populate title/description client-side, but production
    can still receive partial payloads (stale JS, blocked fetch, or save before
    autofill completes). This keeps persisted records complete without forcing a
    second edit pass.

    `existing` is the record being updated, and must be passed on every update.
    Without it this filled any field the *payload* lacked, which cannot tell a
    new record from a partial edit of an existing one: a rights-only update
    carrying just video_url looked identical to a blank create, so the scrape
    ran and overwrote curated text with YouTube's boilerplate, silently, on a
    200.  That happened to a real record on 20 September 2026.  A field is
    missing only when neither the payload nor the stored record supplies it.
    """
    if not isinstance(payload, dict):
        return payload

    video_url = str(payload.get("video_url") or "").strip()
    if not video_url or not _YT_ID_RE.search(video_url):
        return payload

    def already_have(field: str) -> bool:
        if str(payload.get(field) or "").strip():
            return True
        return bool(str((existing or {}).get(field) or "").strip())

    if any(already_have(field) for field in _ENRICHABLE_VIDEO_FIELDS):
        return payload

    try:
        meta = await _youtube_metadata(video_url)
    except HTTPException:
        return payload
    except Exception:
        return payload

    for field in _ENRICHABLE_VIDEO_FIELDS:
        if not already_have(field):
            value = str(meta.get(field) or "").strip()
            if value:
                payload[field] = value

    return payload


def _save_videos(entries: List[Dict[str, Any]]) -> None:
    """Write the whole file atomically so a crash mid-write can't truncate it.

    load_jsonl stops at the first unparseable line, so a half-written file would
    silently drop every video after the break rather than erroring.
    """
    tmp_path = VIDEOS_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp_path, VIDEOS_PATH)


def _next_video_id(entries: List[Dict[str, Any]]) -> str:
    max_n = 0
    for entry in entries:
        match = re.search(r"(\d+)$", str(entry.get("id") or ""))
        if match:
            max_n = max(max_n, int(match.group(1)))
    return f"vid_{max_n + 1:03d}"


def _apply_video_payload(target: Dict[str, Any], payload: Dict[str, Any]) -> None:
    """Copy the editable fields off a request body onto a record.

    video_url is validated here rather than only on read: an unusable URL should
    be refused at the point the curator can still fix it, not silently swallowed
    and then filtered out of the page with no explanation.
    """
    url = (payload.get("video_url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="video_url is required")
    if not _SAFE_LINK_SCHEME_RE.match(url):
        raise HTTPException(
            status_code=400,
            detail="video_url must start with http:// or https://",
        )
    target["video_url"] = url

    # Optional thumbnail shown on the public videos page when present.
    if "thumbnail_url" in payload:
        thumbnail = (payload.get("thumbnail_url") or "").strip()
        if thumbnail and not _SAFE_LINK_SCHEME_RE.match(thumbnail):
            raise HTTPException(
                status_code=400,
                detail="thumbnail_url must start with http:// or https://",
            )
        target["thumbnail_url"] = thumbnail

    if "category" in payload:
        raw_category = payload.get("category")
        if isinstance(raw_category, list):
            category_parts = [str(part or "").strip() for part in raw_category]
            target["category"] = ", ".join(part for part in category_parts if part)
        else:
            target["category"] = (raw_category or "").strip()

    for field in ("title", "description", "video_credit", "video_credit_url", "channel_name", "channel_url", "tags",
                  "museum_id", "rights_note", "rights_expires", "curator_note"):
        if field in payload:
            target[field] = (payload.get(field) or "").strip()

    if "duration" in payload:
        target["duration"] = _normalize_duration(payload.get("duration"))

    # Refuse an unrecognised status at write time.  Stored unrecognised, it
    # would read as "not cleared" and the video would silently vanish from the
    # page with the curator seeing only a successful save.
    if "rights_status" in payload:
        status = (payload.get("rights_status") or "").strip().lower()
        if status and status not in _RIGHTS_KNOWN:
            raise HTTPException(
                status_code=400,
                detail=f"rights_status must be one of {sorted(_RIGHTS_KNOWN)}",
            )
        target["rights_status"] = status

    if "video_start" in payload:
        raw_start = payload.get("video_start")
        if raw_start in (None, ""):
            target.pop("video_start", None)
        else:
            try:
                target["video_start"] = max(0, int(raw_start))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="video_start must be a whole number of seconds")

    if "display_order" in payload:
        raw_order = payload.get("display_order")
        if raw_order in (None, ""):
            target.pop("display_order", None)
        else:
            try:
                target["display_order"] = int(raw_order)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="display_order must be a number")

    # Pre-fill a standard rights note for YouTube, but do not overwrite a
    # curator-entered note.
    if _YT_ID_RE.search(target.get("video_url", "")) and not str(target.get("rights_note") or "").strip():
        target["rights_note"] = "Embeddable under YouTube Terms of Service"


# ── Backup ───────────────────────────────────────────────────────────────────
# Everything a curator edits through the admin screens lives on the Render
# persistent disk, not in git: videos, FAQ text, glossary, museum pages,
# uploaded images, feedback.  A redeploy keeps it; a lost disk does not.  This
# hands the whole editable set over as one tar.gz so a nightly job on someone's
# own machine can keep dated copies (scripts/backup_site.py).  Admin auth is
# enforced by the middleware like every other /admin/ path.
_BACKUP_SKIP_DIRS = {"tts_cache"}   # regenerable, and by far the largest thing on the disk


@app.get("/admin/backup")
def admin_backup(include_cache: bool = False):
    import tarfile
    import time

    base = _RENDER_DATA_DIR if _persistent_disk_available else CORPORA_DIR
    stamp = time.strftime("%Y%m%d-%H%M%S")
    buf = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for root, dirs, files in os.walk(base):
            rel_root = os.path.relpath(root, base)
            if not include_cache:
                dirs[:] = [d for d in dirs if d not in _BACKUP_SKIP_DIRS]
            for name in files:
                if name.endswith(".tmp"):
                    continue
                full = os.path.join(root, name)
                arc = os.path.join("data", "" if rel_root == "." else rel_root, name)
                tar.add(full, arcname=arc)
                count += 1
        # On the disk the walk above already took it.
        if os.path.exists(FEEDBACK_PATH) and not os.path.abspath(FEEDBACK_PATH).startswith(os.path.abspath(base) + os.sep):
            tar.add(FEEDBACK_PATH, arcname="feedback.jsonl")
            count += 1
        manifest = json.dumps({
            "created": stamp,
            "source_dir": base,
            "persistent_disk": _persistent_disk_available,
            "files": count,
            "include_cache": include_cache,
        }, indent=2).encode("utf-8")
        info = tarfile.TarInfo("MANIFEST.json")
        info.size = len(manifest)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(manifest))
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="submarinedocent-backup-{stamp}.tar.gz"',
            "Cache-Control": "no-store",
            "X-Backup-Files": str(count),
        },
    )


@app.get("/admin/videos")
def get_admin_videos():
    """Return raw video records for the editor, unfiltered.

    Unlike /api/videos this keeps records the public page would drop, so a
    curator can see and repair a broken entry instead of wondering where it went.
    """
    return _load_videos_raw()


@app.get("/admin/videos/youtube-metadata")
async def get_youtube_video_metadata(video_url: str):
    return await _youtube_metadata(video_url)


@app.post("/admin/videos/youtube-metadata")
async def post_youtube_video_metadata(request: Request):
    payload = await request.json()
    if not isinstance(payload, dict):
        payload = {}
    return await _youtube_metadata(str(payload.get("video_url") or ""))


@app.get("/api/youtube-metadata")
async def get_public_youtube_video_metadata(video_url: str):
    return await _youtube_metadata(video_url)


@app.post("/api/youtube-metadata")
async def post_public_youtube_video_metadata(request: Request):
    payload = await request.json()
    if not isinstance(payload, dict):
        payload = {}
    return await _youtube_metadata(str(payload.get("video_url") or ""))


# ── Unpublished pages ────────────────────────────────────────────────────────
# Pages deployed but deliberately not distributed with the source (see
# _unpublished_page_path).  Installing one meant a Render Shell session, which
# is fine once and wrong as a platform: adding a museum should not require
# somebody with production shell access.  These endpoints put it behind the
# admin gate instead.
#
# The name is checked against a fixed set rather than sanitised, because the
# effect of a write here is a page served from our own origin: an arbitrary
# filename would let an admin session install anything, anywhere under the
# static root.  A new unpublished page is a code change, and should be.
_UNPUBLISHED_PAGES = frozenset({"pampanito.html"})
_UNPUBLISHED_MAX_BYTES = 5 * 1024 * 1024


def _unpublished_target(filename: str) -> str:
    if filename not in _UNPUBLISHED_PAGES:
        raise HTTPException(
            status_code=400,
            detail=f"{filename!r} is not an unpublished page. Known: {sorted(_UNPUBLISHED_PAGES)}",
        )
    if not os.path.isdir(_RENDER_DATA_DIR):
        raise HTTPException(
            status_code=503,
            detail=("No persistent disk at /data on this host, so an uploaded page would "
                    "not survive a redeploy. Place the file in web/ instead."),
        )
    os.makedirs(_UNPUBLISHED_WEB_DIR, exist_ok=True)
    return os.path.join(_UNPUBLISHED_WEB_DIR, filename)


@app.get("/admin/unpublished")
def list_unpublished_pages():
    """Which unpublished pages are installed on this host, and from where."""
    out = []
    for name in sorted(_UNPUBLISHED_PAGES):
        resolved = _unpublished_page_path(name)
        on_disk = os.path.join(_UNPUBLISHED_WEB_DIR, name)
        out.append({
            "filename": name,
            "installed": resolved is not None,
            "source": ("persistent disk" if resolved == on_disk
                       else "checkout" if resolved else None),
            "bytes": os.path.getsize(resolved) if resolved else 0,
        })
    return {"persistent_disk": os.path.isdir(_RENDER_DATA_DIR), "pages": out}


@app.post("/admin/unpublished/{filename}")
async def install_unpublished_page(filename: str, file: UploadFile = File(...)):
    """Install or replace an unpublished page on the persistent disk."""
    dest = _unpublished_target(filename)
    tmp = dest + ".tmp"
    total = 0
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = await file.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _UNPUBLISHED_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="Page is larger than 5 MB")
                out.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="Empty upload")
        # Replace atomically: a half-written page is served just as readily as a
        # whole one, and this route exists to put a demo in front of people.
        os.replace(tmp, dest)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return {"status": "installed", "filename": filename, "bytes": total, "path": dest}


@app.delete("/admin/unpublished/{filename}")
def remove_unpublished_page(filename: str):
    """Take an unpublished page down without a deploy."""
    dest = _unpublished_target(filename)
    if not os.path.exists(dest):
        raise HTTPException(status_code=404, detail=f"{filename} is not installed")
    os.remove(dest)
    return {"status": "removed", "filename": filename}


def _museum_names() -> Dict[str, str]:
    """Map museum id -> display name, for labelling rights rows."""
    names: Dict[str, str] = {}
    for row in load_jsonl(_editable_corpus_path("museums.jsonl")) or []:
        mid = str(row.get("id") or "").strip()
        if mid:
            names[mid] = (row.get("name") or "").strip() or mid
    return names


@app.get("/admin/rights")
def get_rights_report():
    """Every third-party asset, who it belongs to, and whether it may be shown.

    The question a curator actually has is "what are we publishing that we have
    not cleared, and whose is it" -- which otherwise means opening several
    editors and remembering what was agreed on the phone. One list answers it,
    including assets that are currently being withheld and would therefore be
    invisible everywhere else.
    """
    names = _museum_names()
    rows: List[Dict[str, Any]] = []

    def add(kind: str, ref: str, label: str, entry: Dict[str, Any]) -> None:
        cleared, status, reason = _rights_state(entry)
        museum_id = str(entry.get("museum_id") or "").strip()
        rows.append({
            "kind": kind,
            "ref": ref,
            "label": label,
            "museum_id": museum_id,
            "museum": names.get(museum_id, "") if museum_id else "",
            "status": status,
            "cleared": cleared,
            "reason": reason,
            "note": (entry.get("rights_note") or "").strip(),
            "expires": (entry.get("rights_expires") or "").strip(),
            "credit": (entry.get("video_credit") or entry.get("citation") or "").strip(),
        })

    for entry in _load_videos_raw():
        add("video", str(entry.get("id") or ""), (entry.get("title") or "").strip(), entry)

    for entry in load_jsonl(FAQ_PATH) or []:
        chunk_id = str(entry.get("chunk_id") or "")
        if (entry.get("video_url") or "").strip():
            add("faq_video", chunk_id, (entry.get("video_caption") or "").strip(), entry)
        for link in entry.get("related_links") or []:
            if isinstance(link, dict) and (link.get("url") or "").strip():
                add("related_link", chunk_id, (link.get("label") or "").strip(), link)

    uncleared = [r for r in rows if not r["cleared"]]
    unrecorded = [r for r in rows if r["status"] == "unrecorded"]
    return {
        "strict": RIGHTS_STRICT,
        "total": len(rows),
        "uncleared": len(uncleared),
        "unrecorded": len(unrecorded),
        "assets": rows,
    }


@app.post("/admin/videos")
async def create_admin_video(request: Request):
    payload = await request.json()
    if not isinstance(payload, dict):
        payload = {}
    payload = await _enrich_video_payload_from_youtube(payload)
    with _videos_write_lock:
        entries = _load_videos_raw()
        entry: Dict[str, Any] = {"id": _next_video_id(entries)}
        _apply_video_payload(entry, payload)
        entry.setdefault("display_order", len(entries) + 1)
        entries.append(entry)
        _save_videos(entries)
    return {"status": "created", "entry": entry}


@app.put("/admin/videos/{video_id}")
async def update_admin_video(video_id: str, request: Request):
    payload = await request.json()
    if not isinstance(payload, dict):
        payload = {}
    # Read the record before enriching, so the fill can see what it already
    # holds, and so the network call happens outside the write lock.
    existing = next((e for e in _load_videos_raw() if str(e.get("id")) == video_id), None)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"{video_id} not found")
    payload = await _enrich_video_payload_from_youtube(payload, existing)
    with _videos_write_lock:
        entries = _load_videos_raw()
        target = next((e for e in entries if str(e.get("id")) == video_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail=f"{video_id} not found")
        _apply_video_payload(target, payload)
        _save_videos(entries)
    return {"status": "updated", "entry": target}


@app.delete("/admin/videos/{video_id}")
def delete_admin_video(video_id: str):
    with _videos_write_lock:
        entries = _load_videos_raw()
        remaining = [e for e in entries if str(e.get("id")) != video_id]
        if len(remaining) == len(entries):
            raise HTTPException(status_code=404, detail=f"{video_id} not found")
        _save_videos(remaining)
    return {"status": "deleted", "id": video_id}


@app.get("/api/videos")
def public_videos(museum_id: str = ""):
    """Return the curated videos, in display order, for the Videos page.

    museum_id narrows the result to one museum's videos, the same way
    /api/faqs does, so a museum page can ask for its own without pulling the
    whole catalogue across the wire and filtering it in the browser.

    Read per request rather than cached at import so editing videos.jsonl takes
    effect on refresh without a restart.  Only entries with a usable video_url
    are returned: this page exists to show video, and a record without one would
    render as a description with an empty frame above it.
    """
    def _order_key(entry: Dict[str, Any]) -> tuple[int, Any]:
        try:
            return (0, int(entry.get("display_order")))
        except (TypeError, ValueError):
            return (1, entry.get("id") or "")

    wanted_museum = str(museum_id or "").strip()

    # No rights fields go out here.  rights_note is the curator's record of a
    # permission and can name the person who gave it; until 16 November 2026 it
    # was served and printed under each video, which put a rights holder's
    # contact on the public page.  The required credit line still goes out, in
    # "video".
    out: List[Dict[str, Any]] = []
    for entry in _load_videos_raw():
        video = _video_payload(entry)
        if not video:
            continue
        entry_museum = str(entry.get("museum_id") or "").strip()
        if wanted_museum and entry_museum != wanted_museum:
            continue
        categories = _video_categories(entry)
        description = (
            (entry.get("description") or "")
            or (entry.get("video_description") or "")
            or (entry.get("video_caption") or "")
        ).strip()
        channel_name = (entry.get("channel_name") or entry.get("video_credit") or "").strip()
        channel_url = (entry.get("channel_url") or entry.get("video_credit_url") or "").strip()
        out.append({
            "id": entry.get("id") or "",
            "title": (entry.get("title") or "").strip(),
            "description": description,
            "tags": (entry.get("tags") or "").strip(),
            "channel_name": channel_name,
            "channel_url": channel_url,
            "duration": _normalize_duration(entry.get("duration")),
            "category": categories[0],
            "categories": categories,
            "video": video,
            "display_order": entry.get("display_order"),
            "museum_id": entry_museum,
        })
    out.sort(key=_order_key)

    # Grouped by category, mirroring the shape /api/faqs returns. There is no
    # separate category corpus for videos, so the sections are ordered by name
    # rather than by anything a curator sets: display_order sequences the videos
    # WITHIN a section and has no bearing on where that section appears.
    # (This comment previously claimed a category's position followed the lowest
    # display_order among its videos. It never did, and the claim cost a wrong
    # decision about where a new category would land.)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in out:
        for category_name in item.get("categories") or [item["category"]]:
            groups.setdefault(category_name, []).append(item)
    ordered_names = sorted(groups.keys(), key=lambda value: value.casefold())
    return [{"category": name, "videos": groups[name]} for name in ordered_names]


_FAQ_CREDIT_MAX = 200


def _faq_credit_for_storage(raw: Any) -> str:
    """A credit line is plain text, one line, shown as written."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="credit must be a string")
    value = " ".join(raw.split())
    if len(value) > _FAQ_CREDIT_MAX:
        raise HTTPException(status_code=400, detail=f"credit is longer than {_FAQ_CREDIT_MAX} characters")
    if "<" in value or ">" in value:
        raise HTTPException(status_code=400, detail="credit is plain text: no < or >")
    return value


@app.post("/admin/faq")
async def create_faq(request: Request):
    """Create a new faq_NNN entry from a simple title + text payload."""
    return _create_faq_entry(await request.json())


def _create_faq_entry(body: Dict[str, Any]) -> Dict[str, Any]:
    """POST /admin/faq's work, shared with the answer review page's Apply."""
    title = (body.get("title") or "").strip()
    text = _normalize_faq_html((body.get("text") or "").strip())
    category = (body.get("category") or "").strip()
    if not title or not text:
        raise HTTPException(status_code=400, detail="title and text are required")
    with _faq_write_lock:
        _validate_faq_write(body)
        faq_nums = [
            int(e["chunk_id"].split("_")[1])
            for e in FAQ_ALL
            if e.get("chunk_id", "").startswith("faq_") and e["chunk_id"].split("_")[1].isdigit()
        ]
        new_num = max(faq_nums) + 1 if faq_nums else 1
        new_id = f"faq_{new_num}"

        # A caller may name the id, but only a draft one. This is how written
        # drafts are loaded: a cod_ record has to arrive as cod_001 to be a
        # draft at all, and forcing faq_NNN here would make every import
        # answerable the moment it landed, skipping review entirely.
        requested = str(body.get("chunk_id") or "").strip()
        if requested:
            stem = requested.split("_")[0]
            if stem not in _draft_prefixes():
                raise HTTPException(
                    status_code=400,
                    detail=f"chunk_id may only be given for a draft prefix: {', '.join(sorted(_draft_prefixes()))}",
                )
            if any(e.get("chunk_id") == requested for e in FAQ_ALL):
                raise HTTPException(status_code=409, detail=f"{requested} already exists")
            new_id = requested

        new_entry: Dict[str, Any] = {
            "chunk_id": new_id,
            "doc_type": "dieselsubs_faq",
            "source": "manual_editor",
            "display_citation": _faq_display_citation(title),
            "title": title,
            "text": text,
            "category": category,
            "slug": _make_slug(title),
            "topic_tags": body.get("topic_tags") or [],
            "authority_level": "reference_faq",
            "era": str(body.get("era") or "").strip() or "ww2",
            "platform": ["us_diesel_electric_submarines"],
        }
        # Fields a draft may carry that the standard shape does not assume.
        # museum_id is the one that matters: it scopes the record to a boat and
        # survives acceptance, because it is a field and not a prefix.
        # review_for and review_note mark a draft the answer review page made
        # for the editor to write.
        for field in ("museum_id", "boat", "source", "slug", "display_order",
                      "review_for", "review_note"):
            value = str(body.get(field) or "").strip()
            if value:
                new_entry[field] = value
        credit = _faq_credit_for_storage(body.get("credit"))
        if credit:
            new_entry["credit"] = credit
        phrasings = _phrasings_for_storage(body.get("phrasings"))
        if phrasings:
            new_entry["phrasings"] = phrasings
        FAQ_ALL.append(new_entry)
        _save_faq_corpus()
    return {"status": "created", "chunk_id": new_id}


@app.put("/admin/faq/{chunk_id}")
async def update_faq(chunk_id: str, request: Request):
    """Update title and/or text of any FAQ entry."""
    return _update_faq_entry(chunk_id, await request.json())


def _update_faq_entry(chunk_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """PUT /admin/faq/{id}'s work, shared with the answer review page's Apply."""
    title = (body.get("title") or "").strip()
    text = _normalize_faq_html((body.get("text") or "").strip())
    entry = next((e for e in FAQ_ALL if e.get("chunk_id") == chunk_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail=f"{chunk_id} not found")
    with _faq_write_lock:
        _validate_faq_write(body)
        # Checked before anything is written, so a rejected phrasing leaves the
        # record exactly as it was.
        phrasings = _phrasings_for_storage(body.get("phrasings")) if "phrasings" in body else None
        credit = _faq_credit_for_storage(body.get("credit")) if "credit" in body else ""
        if "video_id" in body:
            video_id = str(body.get("video_id") or "").strip()
            video_start = _video_start_for_storage(body.get("video_start"))
            if video_id and not chunk_id.startswith(("faq_", "fix_")):
                # Videos never attach to drafts (video plan, 15 September 2026).
                raise HTTPException(status_code=400,
                                    detail="a video can be added once the draft is accepted")
            if video_id and video_id not in {str(v.get("id") or "") for v in _load_videos_raw()}:
                raise HTTPException(status_code=400, detail=f"no video {video_id!r} in the video library")
        if title:
            entry["title"] = title
        if text:
            entry["text"] = text
        # Drafts keep theirs until acceptance, which rewrites it.
        if chunk_id.startswith(("faq_", "fix_")):
            entry["display_citation"] = _faq_display_citation(entry.get("title", ""))
        if "category" in body:
            entry["category"] = (body.get("category") or "").strip()
        # Who reviewed the entry, shown under the answer ("Reviewed by the
        # Wisconsin Maritime Museum.").  A field of its own, never in the
        # answer text, which retrieval scores (decision 7).  Only touched when
        # sent; empty removes it.
        if "credit" in body:
            if credit:
                entry["credit"] = credit
            else:
                entry.pop("credit", None)
        if "era" in body:
            entry["era"] = str(body.get("era") or "").strip() or "ww2"
        # Only touched when sent, like category, so an editor that does not know
        # the field cannot clear it.  An empty value removes it.  Writing a boat
        # also retires pampanito_specific, the flag it replaces: two fields
        # saying the same thing drift apart.
        if "boat" in body:
            boat = (body.get("boat") or "").strip()
            if boat:
                entry["boat"] = boat
            else:
                entry.pop("boat", None)
            entry.pop("pampanito_specific", None)
        # Only touched when the caller sends the key, so an ordinary title/text
        # save from the editor can't silently drop a record's links.  Stored
        # through the same validator that serves them, so an unsafe URL is
        # rejected at write time rather than persisting and being filtered on
        # every later read.  An empty list clears them.
        if "related_links" in body:
            entry["related_links"] = _related_links_for_storage(body.get("related_links"))
        # Same contract: only touched when sent, and an empty list removes it.
        if phrasings is not None:
            if phrasings:
                entry["phrasings"] = phrasings
            else:
                entry.pop("phrasings", None)
        # A video from the library: only touched when sent, like the fields
        # above.  The library supplies the URL, credit and rights (see
        # _faq_video_source), so any copies of them on the record are dropped
        # and one place decides.  museum_id is left alone: on a FAQ it scopes the
        # record to a museum page.  An empty video_id removes the video, whether
        # it came from the library or was carried on the record.
        if "video_id" in body:
            for field in ("video_url", "video_credit", "video_credit_url",
                          "rights_status", "rights_note", "rights_expires"):
                entry.pop(field, None)
            if video_id:
                entry["video_id"] = video_id
                caption = str(body.get("video_caption") or "").strip()
                for field, value in (("video_start", video_start), ("video_caption", caption)):
                    if value:
                        entry[field] = value
                    else:
                        entry.pop(field, None)
            else:
                for field in ("video_id", "video_start", "video_caption"):
                    entry.pop(field, None)
        # Same contract as related_links: only touched when the key is sent, so
        # an ordinary text save can't strip a record's video.  Sending an empty
        # video_url clears the whole attachment rather than leaving orphaned
        # caption and credit fields behind.
        if "video_url" in body:
            video_url = (body.get("video_url") or "").strip()
            if not video_url:
                # Not RIGHTS_FIELDS: on a FAQ, museum_id scopes the record to a
                # museum page and has nothing to do with its video.  Until
                # 16 November 2026 this clear removed it.
                for field in ("video_url", "video_id", "video_start", "video_caption",
                              "video_credit", "video_credit_url",
                              "rights_status", "rights_note", "rights_expires"):
                    entry.pop(field, None)
            elif not _SAFE_LINK_SCHEME_RE.match(video_url):
                raise HTTPException(
                    status_code=400,
                    detail="video_url must start with http:// or https://",
                )
            else:
                entry["video_url"] = video_url
                # museum_id is left alone here too, for the same reason.
                for field in ("video_caption", "video_credit", "video_credit_url",
                              "rights_note", "rights_expires"):
                    if field in body:
                        entry[field] = (body.get(field) or "").strip()
                # Rejected at write time for the same reason as on videos.jsonl:
                # stored unrecognised it reads as not-cleared, and the video
                # would vanish while the curator saw a successful save.
                if "rights_status" in body:
                    status = (body.get("rights_status") or "").strip().lower()
                    if status and status not in _RIGHTS_KNOWN:
                        raise HTTPException(
                            status_code=400,
                            detail=f"rights_status must be one of {sorted(_RIGHTS_KNOWN)}",
                        )
                    entry["rights_status"] = status
                if "video_start" in body:
                    raw_start = body.get("video_start")
                    if raw_start in (None, ""):
                        entry.pop("video_start", None)
                    else:
                        try:
                            entry["video_start"] = max(0, int(raw_start))
                        except (TypeError, ValueError):
                            raise HTTPException(
                                status_code=400,
                                detail="video_start must be a whole number of seconds",
                            )
        _save_faq_corpus()
    return {"status": "saved", "chunk_id": chunk_id}


@app.post("/admin/faqs/reorder")
async def reorder_faqs(request: Request):
    """Persist the display order of FAQs within a category.

    Body: {"category": str, "ordered_ids": [chunk_id, ...]}. Assigns
    display_order in steps of 10 following the given order; FAQs not listed
    are left untouched.
    """
    payload = await request.json()
    ordered_ids = payload.get("ordered_ids")
    if not isinstance(ordered_ids, list):
        raise HTTPException(status_code=400, detail="ordered_ids must be a list")
    with _faq_write_lock:
        entries_by_id = {e.get("chunk_id"): e for e in FAQ_ALL}
        order = 0
        for chunk_id in ordered_ids:
            entry = entries_by_id.get(chunk_id)
            if entry is None:
                continue
            entry["display_order"] = order
            order += 10
        _save_faq_corpus()
    return {"status": "saved"}


@app.post("/admin/faq/{chunk_id}/accept")
async def accept_faq(chunk_id: str, request: Request):
    """Promote a draft FAQ entry to an accepted faq_NNN entry.

    An optional JSON body may carry accepted_by, recorded on the entry. Who
    accepted a record is part of its provenance: "reviewed" with no reviewer
    is a claim nobody can check.
    """
    allowed = _draft_prefixes()
    if chunk_id.split("_")[0] not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Only draft entries can be accepted; prefixes: {', '.join(sorted(allowed))}",
        )
    accepted_by = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            accepted_by = str(body.get("accepted_by") or "").strip()
    except Exception:
        accepted_by = ""
    entry = next((e for e in FAQ_ALL if e.get("chunk_id") == chunk_id), None)
    if not entry:
        raise HTTPException(status_code=404, detail=f"{chunk_id} not found")
    with _faq_write_lock:
        faq_nums = [
            int(e["chunk_id"].split("_")[1])
            for e in FAQ_ALL
            if e.get("chunk_id", "").startswith("faq_") and e["chunk_id"].split("_")[1].isdigit()
        ]
        new_num = max(faq_nums) + 1 if faq_nums else 1
        new_id = f"faq_{new_num}"
        old_id = entry["chunk_id"]
        entry["chunk_id"] = new_id
        # Normalise fields so the accepted entry matches the standard faq_ schema
        entry.setdefault("slug", _make_slug(entry.get("title", "")))
        entry.setdefault("topic_tags", [])
        entry.setdefault("authority_level", "reference_faq")
        entry.setdefault("era", "ww2")
        entry.setdefault("platform", ["us_diesel_electric_submarines"])
        # Acceptance used to erase provenance: a chunk generated from a museum's
        # tour stopped saying so the moment it was promoted, and the 2026-09-17
        # removal had to reconstruct the lineage from the accepted_from_* id
        # pattern to find the two chunks that were answerable.  A rights question
        # answerable only by pattern-matching an id prefix is one rename from
        # unanswerable.
        if entry.get("source") and not entry.get("original_source"):
            entry["original_source"] = entry["source"]
        entry["source"] = f"accepted_from_{old_id}"
        if accepted_by:
            entry["accepted_by"] = accepted_by
        entry["display_citation"] = _faq_display_citation(entry.get("title", new_id))
        entry.pop("type", None)  # pam_ entries carry a spurious "type" key
        _save_faq_corpus()
    return {"status": "accepted", "old_id": old_id, "new_id": new_id}


@app.delete("/admin/faq/{chunk_id}")
def delete_faq(chunk_id: str):
    """Permanently remove a FAQ entry from the corpus.

    Allows deleting both generated (der_/pam_/fix_) entries and the curated
    faq_ entries shown in the per-category editor, whose "Delete entry" button
    targets this endpoint.
    """
    if chunk_id.split("_")[0] not in (_draft_prefixes() | {"faq"}):
        raise HTTPException(status_code=400, detail="Only der_, pam_, fix_, faq_ entries can be deleted")
    with _faq_write_lock:
        idx = next((i for i, e in enumerate(FAQ_ALL) if e.get("chunk_id") == chunk_id), None)
        if idx is None:
            raise HTTPException(status_code=404, detail=f"{chunk_id} not found")
        FAQ_ALL.pop(idx)
        _save_faq_corpus()
    return {"status": "deleted", "chunk_id": chunk_id}


@app.post("/admin/import-sql")
async def import_sql(sql_file: UploadFile = File(...)):
    """
    Import FAQ corpus from an uploaded phpMyAdmin SQL dump.

    Staff workflow (no technical help needed):
      1. phpMyAdmin → Export → download .sql file
      2. Open /faq_editor.html → click "Import from dieselsubs.com" → pick the file
      3. Done — corpus updated immediately, no server restart required.
    """
    import sys
    sys.path.insert(0, BASE_DIR)
    try:
        from sync_from_sql import sync_from_string
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"sync_from_sql not found: {e}")

    content = await sql_file.read()
    sql_text = content.decode("utf-8", errors="replace")

    try:
        with _faq_write_lock:
            stats = sync_from_string(sql_text, FAQ_ALL, _save_faq_corpus)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to parse SQL: {e}")

    return {"status": "ok", **stats}


# ------------------------------------------------------------
# Medal of Honor recipients
# ------------------------------------------------------------

# Edited on the live site, so on the persistent disk (30 October 2026): see
# _ETERNAL_PATROL_PATH.
_MOH_PATH = _editable_corpus_path("moh_recipients.jsonl")
_moh_cache: list | None = None
_moh_write_lock = threading.Lock()


def _load_moh() -> list:
    global _moh_cache
    if _moh_cache is not None:
        return _moh_cache
    entries = []
    if os.path.exists(_MOH_PATH):
        with open(_MOH_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except Exception:
                        pass
    _moh_cache = entries
    return entries


def _save_moh() -> None:
    entries = _load_moh()
    tmp = _MOH_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, _MOH_PATH)


def _next_moh_id(entries: list) -> int:
    existing = [int(e.get("id") or 0) for e in entries]
    return max(existing) + 1 if existing else 1


@app.get("/api/moh-recipients")
def get_moh_recipients():
    return _load_moh()


@app.post("/admin/moh-recipients")
async def create_moh_recipient(request: Request):
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    entries = _load_moh()
    new_entry = {
        "id": _next_moh_id(entries),
        "name": name,
        "rank_unit": (body.get("rank_unit") or "").strip(),
        "date_awarded": (body.get("date_awarded") or "").strip(),
        "posthumous": bool(body.get("posthumous")),
        "citation_summary": (body.get("citation_summary") or "").strip(),
    }
    with _moh_write_lock:
        entries.append(new_entry)
        _save_moh()
    return {"status": "created", "entry": new_entry}


@app.put("/admin/moh-recipients/{entry_id}")
async def update_moh_recipient(entry_id: int, request: Request):
    entries = _load_moh()
    target = next((e for e in entries if int(e.get("id") or 0) == entry_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Recipient not found")
    body = await request.json()
    with _moh_write_lock:
        for field in ("name", "rank_unit", "date_awarded", "citation_summary"):
            if field in body:
                target[field] = (body[field] or "").strip()
        if "posthumous" in body:
            target["posthumous"] = bool(body["posthumous"])
        _save_moh()
    return {"status": "updated", "entry": target}


@app.delete("/admin/moh-recipients/{entry_id}")
def delete_moh_recipient(entry_id: int):
    entries = _load_moh()
    original_len = len(entries)
    entries[:] = [e for e in entries if int(e.get("id") or 0) != entry_id]
    if len(entries) == original_len:
        raise HTTPException(status_code=404, detail="Recipient not found")
    with _moh_write_lock:
        _save_moh()
    return {"status": "deleted", "entry_id": entry_id}


# ------------------------------------------------------------
# Museums
# ------------------------------------------------------------

_MUSEUMS_PATH = _editable_corpus_path("museums.jsonl")
_museums_cache: list | None = None
_museums_write_lock = threading.Lock()


def _load_museums() -> list:
    global _museums_cache
    if _museums_cache is not None:
        return _museums_cache
    museums = []
    if os.path.exists(_MUSEUMS_PATH):
        with open(_MUSEUMS_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        museums.append(json.loads(line))
                    except Exception:
                        pass
    _museums_cache = museums
    return museums


def _save_museums() -> None:
    museums = _load_museums()
    tmp = _MUSEUMS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in museums:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, _MUSEUMS_PATH)


_MUSEUM_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Top-level addresses the site answers itself, so no museum may take them as a
# slug: a museum called "recommendations" would never be reached, because the
# short URL below answers first, and nothing would say so.
RESERVED_MUSEUM_SLUGS = frozenset({"recommendations"})


def _clean_museum_slug(raw: Any, museums: list, self_id: int | None = None) -> str:
    """Validate a museum slug, or raise.

    The slug becomes a top-level URL, so it is checked rather than sanitised:
    silently rewriting what a curator typed would give them a page at an
    address they did not choose and cannot guess.  Two museums answering to
    one slug is worse still -- the second is unreachable and nothing says so.
    """
    slug = str(raw or "").strip().lower()
    if not slug:
        return ""
    if not _MUSEUM_SLUG_RE.match(slug):
        raise HTTPException(
            status_code=400,
            detail="slug must be lowercase letters, digits and hyphens, starting with a letter or digit",
        )
    if slug in RESERVED_MUSEUM_SLUGS:
        raise HTTPException(
            status_code=409,
            detail=f"slug {slug!r} is reserved: the site already answers at /{slug}",
        )
    for m in museums:
        if self_id is not None and int(m.get("id") or 0) == self_id:
            continue
        if str(m.get("slug") or "").strip().lower() == slug:
            raise HTTPException(
                status_code=409,
                detail=f"slug {slug!r} is already used by museum {m.get('id')}",
            )
    return slug


def _museum_by_slug(slug: str) -> Optional[Dict[str, Any]]:
    slug = (slug or "").strip().lower()
    if not slug:
        return None
    for m in _load_museums():
        if str(m.get("slug") or "").strip().lower() == slug:
            return m
    return None


# Museum page profile: the per-museum fields the museum page template renders
# above the boat's records (header, fact strip, About, Patrols, Highlights).
# All plain text, escaped by the page; paragraphs are separated by blank lines.
# Name, photo, credit and website are the existing fields, not repeated here.
_MUSEUM_PROFILE_TEXT = {"hull_number": 40, "boat_class": 80, "tagline": 300,
                        "about": 4000, "museum_text": 4000}
_MUSEUM_PATROL_FIELDS = {"dates": 120, "area": 300, "result": 1200}
_MUSEUM_HIGHLIGHT_KINDS = ("callout", "card")


def _clean_museum_profile(body: Dict[str, Any]) -> Dict[str, Any]:
    """The profile fields present in body, validated, or raise 400.

    Called before anything is mutated, so a bad patrol never leaves a museum
    half-edited.  An empty string or empty list clears a field.
    """
    out: Dict[str, Any] = {}

    def bad(detail: str):
        raise HTTPException(status_code=400, detail=detail)

    for field, limit in _MUSEUM_PROFILE_TEXT.items():
        if field in body:
            value = body[field]
            if value is not None and not isinstance(value, str):
                bad(f"{field} must be a string")
            value = (value or "").strip()
            if len(value) > limit:
                bad(f"{field} is longer than {limit} characters")
            out[field] = value
    if "patrols_sources" in body:
        # Every source the patrol list draws on, in order: a label and an
        # optional link (http(s), or a path on this site such as an FAQ search).
        sources = body["patrols_sources"] or []
        if not isinstance(sources, list) or len(sources) > 6:
            bad("patrols_sources must be a list of at most 6 entries")
        cleaned = []
        for i, src in enumerate(sources, 1):
            if not isinstance(src, dict):
                bad(f"patrols source {i} must be an object")
            label = str(src.get("label") or "").strip()
            url = str(src.get("url") or "").strip()
            if not label or len(label) > 300:
                bad(f"patrols source {i} needs a label of at most 300 characters")
            if url and not (_SAFE_LINK_SCHEME_RE.match(url) or (url.startswith("/") and not url.startswith("//"))):
                bad(f"patrols source {i}: url must start with http://, https://, or /")
            cleaned.append({"label": label, "url": url})
        out["patrols_sources"] = cleaned
    if "patrols" in body:
        patrols = body["patrols"] or []
        if not isinstance(patrols, list) or len(patrols) > 30:
            bad("patrols must be a list of at most 30 entries")
        cleaned = []
        for i, p in enumerate(patrols, 1):
            if not isinstance(p, dict):
                bad(f"patrol {i} must be an object")
            entry: Dict[str, Any] = {}
            for field, limit in _MUSEUM_PATROL_FIELDS.items():
                value = p.get(field)
                if value is not None and not isinstance(value, str):
                    bad(f"patrol {i}: {field} must be a string")
                value = (value or "").strip()
                if len(value) > limit:
                    bad(f"patrol {i}: {field} is longer than {limit} characters")
                entry[field] = value
            label = p.get("label")
            entry["label"] = str(label).strip() if label not in (None, "") else f"Patrol {i}"
            entry["key"] = bool(p.get("key"))
            if not (entry["dates"] or entry["area"] or entry["result"]):
                bad(f"patrol {i} is empty")
            cleaned.append(entry)
        out["patrols"] = cleaned
    if "highlights" in body:
        items = body["highlights"] or []
        if not isinstance(items, list) or len(items) > 12:
            bad("highlights must be a list of at most 12 entries")
        cleaned = []
        for i, h in enumerate(items, 1):
            if not isinstance(h, dict):
                bad(f"highlight {i} must be an object")
            kind = str(h.get("kind") or "card").strip()
            if kind not in _MUSEUM_HIGHLIGHT_KINDS:
                bad(f"highlight {i}: kind must be one of {', '.join(_MUSEUM_HIGHLIGHT_KINDS)}")
            title = str(h.get("title") or "").strip()
            text = str(h.get("text") or "").strip()
            if not title or len(title) > 200 or len(text) > 1200:
                bad(f"highlight {i} needs a title of at most 200 characters and text of at most 1200")
            cleaned.append({"kind": kind, "title": title, "text": text})
        out["highlights"] = cleaned
    if "museum_name" in body:
        # The museum's own name ("Wisconsin Maritime Museum"), for the partner
        # line and the visit block.  location mixes it with the town.
        value = body["museum_name"]
        if value is not None and not isinstance(value, str):
            bad("museum_name must be a string")
        value = (value or "").strip()
        if len(value) > 120:
            bad("museum_name is longer than 120 characters")
        out["museum_name"] = value
    if "partner_status" in body:
        value = str(body["partner_status"] or "independent").strip()
        if value not in _MUSEUM_PARTNER_STATUSES:
            bad(f"partner_status must be one of: {', '.join(_MUSEUM_PARTNER_STATUSES)}")
        out["partner_status"] = value
    if "partner_since" in body:
        value = str(body["partner_since"] or "").strip()
        if value:
            try:
                import datetime
                datetime.date.fromisoformat(value)
            except ValueError:
                bad("partner_since must be a date, YYYY-MM-DD")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                bad("partner_since must be a date, YYYY-MM-DD")
        out["partner_since"] = value
    if "brand" in body:
        out["brand"] = _clean_museum_brand(body["brand"], bad)
    if "visit" in body:
        out["visit"] = _clean_museum_visit(body["visit"], bad)
    return out


# Partner status decides what the page says about the museum (Cobia showcase,
# decision 1, 11 December 2026): a partner page says the museum stands behind
# it; an independent page says plainly that it does not.
_MUSEUM_PARTNER_STATUSES = ("independent", "partner")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# The museum page's background.  An accent colour must stay readable on it.
_MUSEUM_PAGE_BACKGROUND = "#0a0f1a"
_MIN_ACCENT_CONTRAST = 4.5
# Every visit link the bar and the foot block can show, in the order the
# report lists them.  /go/{museum_id}/{key} resolves exactly these keys.
_VISIT_URL_KEYS = ("tickets_url", "hours_url", "plan_url", "donate_url", "membership_url")
_VISIT_MAX_LINKS = 4


def _contrast_ratio(a: str, b: str) -> float:
    """WCAG contrast ratio between two #rrggbb colours."""
    def luminance(hex_color: str) -> float:
        channels = []
        for i in (1, 3, 5):
            c = int(hex_color[i:i + 2], 16) / 255
            channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        r, g, bl = channels
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _https_only(value: Any, label: str, bad) -> str:
    url = str(value or "").strip()
    if url and not url.lower().startswith("https://"):
        bad(f"{label} must start with https://")
    if len(url) > 500:
        bad(f"{label} is longer than 500 characters")
    return url


def _clean_museum_brand(raw: Any, bad) -> Dict[str, str]:
    """The museum's own logo and colour.  Empty until the museum sends them;
    a logo is never taken from a museum's website (decision 2)."""
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        bad("brand must be an object")
    logo_url = str(raw.get("logo_url") or "").strip()
    if logo_url and not (logo_url.lower().startswith("https://") or logo_url.startswith("/museum_uploads/")):
        bad("brand.logo_url must start with https:// or /museum_uploads/")
    logo_alt = str(raw.get("logo_alt") or "").strip()
    if logo_url and not logo_alt:
        bad("brand.logo_alt is required with a logo: say whose logo it is")
    if len(logo_alt) > 200:
        bad("brand.logo_alt is longer than 200 characters")
    accent = str(raw.get("accent_color") or "").strip()
    if accent:
        if not _HEX_COLOR_RE.match(accent):
            bad("brand.accent_color must be #rrggbb")
        ratio = _contrast_ratio(accent, _MUSEUM_PAGE_BACKGROUND)
        if ratio < _MIN_ACCENT_CONTRAST:
            bad(f"brand.accent_color {accent} has {ratio:.2f}:1 contrast with the page background "
                f"{_MUSEUM_PAGE_BACKGROUND}; at least {_MIN_ACCENT_CONTRAST}:1 is needed")
        accent = accent.lower()
    brand = {"logo_url": logo_url, "logo_alt": logo_alt, "accent_color": accent}
    return brand if any(brand.values()) else {}


def _clean_museum_visit(raw: Any, bad) -> Dict[str, Any]:
    """Where to send a visitor: the museum's own pages, never copies of them.
    Hours are a link, not text (decision 4); address and phone are stored."""
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        bad("visit must be an object")
    visit: Dict[str, Any] = {}
    for key in _VISIT_URL_KEYS:
        visit[key] = _https_only(raw.get(key), f"visit.{key}", bad)
    for key, limit in (("address", 200), ("phone", 40)):
        value = str(raw.get(key) or "").strip()
        if len(value) > limit:
            bad(f"visit.{key} is longer than {limit} characters")
        visit[key] = value
    links = raw.get("links") or []
    if not isinstance(links, list) or len(links) > _VISIT_MAX_LINKS:
        bad(f"visit.links must be a list of at most {_VISIT_MAX_LINKS} entries")
    cleaned = []
    for i, link in enumerate(links, 1):
        if not isinstance(link, dict):
            bad(f"visit link {i} must be an object")
        label = str(link.get("label") or "").strip()
        url = _https_only(link.get("url"), f"visit link {i}", bad)
        if not label or len(label) > 80 or not url:
            bad(f"visit link {i} needs a label of at most 80 characters and an https:// url")
        cleaned.append({"label": label, "url": url})
    visit["links"] = cleaned
    has_any = any(visit[k] for k in _VISIT_URL_KEYS) or visit["address"] or visit["phone"] or cleaned
    return visit if has_any else {}


# A museum may answer at its own hostname (decision 3).  Never one of the
# main site's own names: one bad entry would hand the site's home page to one
# boat and make every admin page 404.
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
MAIN_SITE_HOSTS = set(_csv_env("MAIN_SITE_HOSTS", "submarinedocent.org,www.submarinedocent.org"))
_MUSEUM_MAX_HOSTS = 3


def _clean_museum_hosts(raw: Any, museums: list, self_id: int) -> List[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > _MUSEUM_MAX_HOSTS:
        raise HTTPException(status_code=400, detail=f"hosts must be a list of at most {_MUSEUM_MAX_HOSTS} hostnames")
    hosts: List[str] = []
    for value in raw:
        host = str(value or "").strip().lower()
        if not _HOSTNAME_RE.match(host):
            raise HTTPException(status_code=400, detail=f"{host!r} is not a hostname (lowercase, no scheme, no path)")
        if host in MAIN_SITE_HOSTS or host in LEGACY_DOMAIN_HOSTS:
            raise HTTPException(status_code=400, detail=f"{host} is one of the main site's own names")
        if host not in hosts:
            hosts.append(host)
    for m in museums:
        if int(m.get("id") or 0) == self_id:
            continue
        taken = set(m.get("hosts") or [])
        for host in hosts:
            if host in taken:
                raise HTTPException(status_code=409, detail=f"host {host} is already used by museum {m.get('id')}")
    return hosts


def _museum_canonical_url(museum: Dict[str, Any]) -> str:
    """The one address search engines should list for a museum's page: its
    own hostname when it has one, so both addresses count as one page."""
    hosts = museum.get("hosts") or []
    return f"https://{hosts[0]}/" if hosts else ""


def _museum_host_page(museum: Dict[str, Any]) -> Response:
    """museums.html, served at / on a museum host, with its canonical link in
    the HTML itself so a crawler that runs no script still reads it."""
    with open(os.path.join(WEB_DIR, "museums.html"), encoding="utf-8") as fh:
        page = fh.read()
    canonical = _museum_canonical_url(museum)
    if canonical:
        page = page.replace("</head>", f'  <link rel="canonical" href="{html.escape(canonical)}">\n</head>', 1)
    return Response(page, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


def _museum_by_host(host: str) -> Optional[Dict[str, Any]]:
    host = (host or "").strip().lower()
    if not host or host in MAIN_SITE_HOSTS:
        return None
    try:
        museums = _load_museums()
    except Exception:
        return None
    for m in museums:
        if host in (m.get("hosts") or []):
            return m
    return None


def _next_museum_id(museums: list) -> int:
    existing = [int(m.get("id") or 0) for m in museums]
    return max(existing) + 1 if existing else 1


@app.get("/api/museums")
def get_museums():
    return _load_museums()


@app.get("/api/museums/by-host")
def museum_by_host(request: Request):
    """Which museum this hostname belongs to, so museums.html can show it at
    / on the museum's own address, where there is no ?museum= parameter.

    On any other host the answer is museum_id null with a 200, not a 404: the
    shared header asks once per visit on every page, and a 404 would put a
    console error on the main site's pages (11 December 2026)."""
    museum = _museum_by_host(_request_host(request))
    if museum is None:
        return {"museum_id": None}
    return {"museum_id": museum.get("id"), "name": museum.get("name"),
            "canonical": _museum_canonical_url(museum)}


# ── Visit clicks ─────────────────────────────────────────────────────────────
# Each visit button goes through /go/{museum_id}/{key}: the URL comes from the
# museum's record, never from the request, so this cannot become an open
# redirect (decision 5).  One line per click: the museum, the button and the
# day.  No address, browser, referrer or time of day, the same rule as the
# question log.
VISIT_CLICKS_PATH = (
    os.path.join(_RENDER_DATA_DIR, "visit_clicks.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "visit_clicks.jsonl")
)
_visit_clicks_lock = threading.Lock()
_visit_clicks_last_compact: float = 0.0
_VISIT_KEY_FIELDS = {"tickets": "tickets_url", "hours": "hours_url", "plan": "plan_url",
                     "donate": "donate_url", "membership": "membership_url"}
# The words on the buttons, which the monthly report uses instead of the keys.
VISIT_KEY_LABELS = {"tickets": "Buy tickets", "hours": "Hours and directions", "plan": "Plan your visit",
                    "donate": "Donate", "membership": "Become a member"}


def _visit_url(museum: Dict[str, Any], key: str) -> str:
    visit = museum.get("visit") or {}
    if key in _VISIT_KEY_FIELDS:
        return str(visit.get(_VISIT_KEY_FIELDS[key]) or "").strip()
    match = re.fullmatch(r"link([1-9])", key)
    if match:
        links = visit.get("links") or []
        n = int(match.group(1))
        if n <= len(links):
            return str(links[n - 1].get("url") or "").strip()
    return ""


def _compact_visit_clicks() -> None:
    """Drop clicks older than 12 months, as the question log does."""
    import datetime
    cutoff = (datetime.date.today() - datetime.timedelta(days=365)).isoformat()
    if not os.path.exists(VISIT_CLICKS_PATH):
        return
    kept = []
    with open(VISIT_CLICKS_PATH, "r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                if json.loads(raw).get("date", "") >= cutoff:
                    kept.append(raw)
            except Exception:
                kept.append(raw)
    tmp = VISIT_CLICKS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(kept) + ("\n" if kept else ""))
    os.replace(tmp, VISIT_CLICKS_PATH)


def _append_visit_click(museum_id: int, key: str) -> None:
    import datetime
    global _visit_clicks_last_compact
    line = json.dumps({"museum_id": museum_id, "key": key, "date": datetime.date.today().isoformat()})
    try:
        with _visit_clicks_lock:
            now = time.time()
            if now - _visit_clicks_last_compact > 86400:
                _compact_visit_clicks()
                _visit_clicks_last_compact = now
            with open(VISIT_CLICKS_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:
        # A click that cannot be counted still reaches the museum.
        print(f"[VISIT_CLICKS] write failed: {exc}")


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if raw:
                try:
                    rows.append(json.loads(raw))
                except Exception:
                    pass
    return rows


def _museum_report(museum: Dict[str, Any], month: str) -> Dict[str, Any]:
    """One month of what visitors asked about a boat and where they went.

    Built from the question log and the click log, which never record test
    traffic or who anyone is.  Terms (museum-pages plan, 11 December 2026):
    answered from a verified FAQ is a faq_ or fix_ record; from the fallback
    source is a quoted answer with no record (the 1946 manual); not answered is
    a refusal or the floor's fallback; a one- or two-word question offered
    suggestions is counted on its own.
    """
    mid = str(museum.get("id"))
    with _ask_log_lock:
        asks = [r for r in _read_jsonl(ASK_LOG_PATH) if str(r.get("date", "")).startswith(month)]
    with _visit_clicks_lock:
        clicks = [r for r in _read_jsonl(VISIT_CLICKS_PATH)
                  if str(r.get("date", "")).startswith(month) and str(r.get("museum_id")) == mid]
    records = {str(e.get("chunk_id")): e for e in FAQ_ALL}
    on_page = [r for r in asks if str(r.get("museum_id") or "") == mid]

    def outcome(r: Dict[str, Any]) -> str:
        fid = r.get("faq_id")
        if fid in ("refusal", "fallback"):
            return "not_answered"
        if fid == "short_query":
            return "short"
        if fid and str(fid).startswith(("faq_", "fix_")):
            return "faq"
        return "fallback_source"

    counts = collections.Counter(outcome(r) for r in on_page)
    elsewhere = [r for r in asks if str(r.get("museum_id") or "") != mid
                 and str((records.get(str(r.get("faq_id"))) or {}).get("museum_id") or "") == mid]
    top = collections.Counter(str(r["faq_id"]) for r in on_page if outcome(r) == "faq")
    gaps: Dict[str, Dict[str, Any]] = {}
    for r in on_page:
        if outcome(r) != "not_answered":
            continue
        text = " ".join(str(r.get("q") or "").split())
        if not text:
            continue
        slot = gaps.setdefault(text.casefold(), {"question": text, "count": 0})
        slot["count"] += 1
    links = (museum.get("visit") or {}).get("links") or []
    labels = dict(VISIT_KEY_LABELS)
    for i, link in enumerate(links, 1):
        labels[f"link{i}"] = link.get("label") or f"Link {i}"
    by_key = collections.Counter(str(r.get("key")) for r in clicks)
    order = list(VISIT_KEY_LABELS) + [f"link{i}" for i in range(1, _VISIT_MAX_LINKS + 1)]
    return {
        "month": month,
        "on_page": {"total": len(on_page), "faq": counts["faq"], "fallback_source": counts["fallback_source"],
                    "not_answered": counts["not_answered"], "short": counts["short"]},
        "elsewhere": len(elsewhere),
        "top": [{"faq_id": fid, "title": (records.get(fid) or {}).get("title") or fid, "count": n}
                for fid, n in top.most_common(20)],
        "gaps": sorted(gaps.values(), key=lambda g: (-g["count"], g["question"].casefold())),
        "clicks": [{"key": k, "label": labels.get(k, k), "count": by_key[k]}
                   for k in sorted(by_key, key=lambda k: order.index(k) if k in order else len(order))],
        "clicks_total": len(clicks),
    }


@app.get("/admin/museums/{museum_id}/report")
def museum_report(museum_id: int, month: str = "", format: str = "html"):
    """The monthly report for one museum: a printable page, or CSV."""
    import datetime
    museum = next((m for m in _load_museums() if int(m.get("id") or 0) == museum_id), None)
    if museum is None:
        raise HTTPException(status_code=404, detail="Museum not found")
    month = (month or datetime.date.today().strftime("%Y-%m")).strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="month must be YYYY-MM")
    rep = _museum_report(museum, month)
    name = museum.get("name") or f"Museum {museum_id}"
    generated = datetime.date.today().isoformat()
    if format == "csv":
        out = io.StringIO()
        import csv
        w = csv.writer(out)
        w.writerow(["section", "item", "count"])
        p = rep["on_page"]
        for item, key in (("Questions asked on the boat's page", "total"),
                          ("Answered from a verified FAQ", "faq"),
                          ("Answered from the fallback source", "fallback_source"),
                          ("Not answered", "not_answered"),
                          ("Too short to answer (suggestions offered)", "short")):
            w.writerow(["asked on the boat's page", item, p[key]])
        w.writerow(["asked elsewhere about the boat", "Questions", rep["elsewhere"]])
        for t in rep["top"]:
            w.writerow(["asked most", t["title"], t["count"]])
        for g in rep["gaps"]:
            w.writerow(["not answered", g["question"], g["count"]])
        for c in rep["clicks"]:
            w.writerow(["sent to the museum's website", c["label"], c["count"]])
        slug = (museum.get("slug") or str(museum_id))
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{slug}-report-{month}.csv"',
                                 "Cache-Control": "no-store"})
    e = html.escape
    p = rep["on_page"]
    empty = not (p["total"] or rep["elsewhere"] or rep["clicks_total"])
    month_label = datetime.date.fromisoformat(month + "-01").strftime("%B %Y")
    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(name)}: visitor report, {e(month_label)}</title>
<style>
body {{ font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif; color: #111; background: #fff;
       max-width: 760px; margin: 32px auto; padding: 0 16px; }}
h1 {{ font-size: 24px; margin: 0 0 4px; }} h2 {{ font-size: 17px; margin: 28px 0 8px; border-bottom: 1px solid #ccc; padding-bottom: 4px; }}
.note {{ color: #555; font-size: 13px; }} table {{ border-collapse: collapse; width: 100%; }}
td, th {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid #e3e3e3; vertical-align: top; }}
td.n, th.n {{ text-align: right; white-space: nowrap; }} .nav a {{ margin-right: 12px; }}
@media print {{ .nav {{ display: none; }} body {{ margin: 0; }} }}
</style></head><body>
<p class="nav"><a href="?month={e(month)}&amp;format=csv">Download CSV</a></p>
<h1>{e(name)}</h1>
<p><strong>Visitor report, {e(month_label)}</strong>. Generated {e(generated)}.</p>
<p class="note">These counts exclude the site's own test traffic. No visitor identities are recorded: the site keeps
the questions people ask and the buttons they press, never who they are.</p>"""]
    if empty:
        parts.append(f"<p><strong>Nothing was recorded for {e(month_label)}.</strong> No questions were asked about "
                     f"this boat and no one used the visit buttons this month.</p>")
    else:
        def table(rows, head):
            return ("<table><tr>" + "".join(f'<th{" class=n" if i else ""}>{e(h)}</th>' for i, h in enumerate(head))
                    + "</tr>" + "".join("<tr>" + "".join(f'<td{" class=n" if i else ""}>{e(str(c))}</td>'
                                                          for i, c in enumerate(r)) + "</tr>" for r in rows)
                    + "</table>")
        parts.append("<h2>Questions asked on your boat's page</h2>")
        parts.append(table([("Total", p["total"]), ("Answered from a verified FAQ", p["faq"]),
                            ("Answered from the fallback source (the 1946 Fleet Type Submarine manual)", p["fallback_source"]),
                            ("Not answered", p["not_answered"]),
                            ("Too short to answer (the visitor was offered suggestions)", p["short"])],
                           ("", "Questions")))
        parts.append("<h2>Questions about your boat asked elsewhere on the site</h2>")
        parts.append(f"<p>{rep['elsewhere']} question{'s' if rep['elsewhere'] != 1 else ''} asked away from this page "
                     f"were answered by one of your boat's entries.</p>")
        parts.append("<h2>What visitors asked most</h2>")
        parts.append(table([(t["title"], t["count"]) for t in rep["top"]], ("Entry", "Times asked"))
                     if rep["top"] else "<p>No question on this page was answered from one of the site's entries.</p>")
        parts.append("<h2>What we couldn't answer</h2>")
        parts.append("<p class=note>The list of gaps to fill: questions asked on this page with no answer, as the "
                     "visitor typed them (contact details already removed), counted once per wording.</p>")
        parts.append(table([(g["question"], g["count"]) for g in rep["gaps"]], ("Question", "Times asked"))
                     if rep["gaps"] else "<p>Every question asked on this page this month got an answer.</p>")
        parts.append("<h2>Visitors sent to your website</h2>")
        parts.append(table([(c["label"], c["count"]) for c in rep["clicks"]], ("Button", "Clicks"))
                     if rep["clicks"] else "<p>No one used the visit buttons this month.</p>")
    parts.append("</body></html>")
    return Response("".join(parts), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.get("/go/{museum_id}/{key}", include_in_schema=False)
def visit_redirect(museum_id: int, key: str, request: Request):
    museum = next((m for m in _load_museums() if int(m.get("id") or 0) == museum_id), None)
    url = _visit_url(museum, key) if museum else ""
    if not url:
        raise HTTPException(status_code=404, detail="Not found")
    if request.headers.get("x-subdocent-test") != "1":
        _append_visit_click(museum_id, key)
    return RedirectResponse(url=url, status_code=302, headers={"Cache-Control": "no-store"})


@app.post("/admin/museums")
async def create_museum(request: Request):
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    museums = _load_museums()
    new_entry = {
        "id": _next_museum_id(museums),
        "name": name,
        "designation": (body.get("designation") or "").strip(),
        "location": (body.get("location") or "").strip(),
        "url": (body.get("url") or "").strip(),
        # The public page reads "website".  Until 11 December 2026 the editor
        # sent "url", which nothing reads.
        "website": (body.get("website") or "").strip(),
        "description": (body.get("description") or "").strip(),
        "slug": _clean_museum_slug(body.get("slug"), museums),
    }
    for field in ("url", "website"):
        if new_entry[field] and not (_SAFE_LINK_SCHEME_RE.match(new_entry[field]) or new_entry[field].startswith("/")):
            raise HTTPException(status_code=400, detail=f"{field} must start with http://, https://, or /")
    with _museums_write_lock:
        museums.append(new_entry)
        _save_museums()
    return {"status": "created", "museum": new_entry}


@app.put("/admin/museums/{museum_id}")
async def update_museum(museum_id: int, request: Request):
    museums = _load_museums()
    target = next((m for m in museums if int(m.get("id") or 0) == museum_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Museum not found")
    body = await request.json()
    # Checked before anything is mutated: raising inside the lock would leave the
    # in-memory record edited and unsaved.
    prospective_url = (body.get("header_image_url", target.get("header_image_url")) or "").strip()
    prospective_credit = (body.get("header_image_credit", target.get("header_image_credit")) or "").strip()
    if prospective_url and not prospective_credit:
        raise HTTPException(
            status_code=400,
            detail="header_image_url requires header_image_credit; a photograph ships with its credit or not at all",
        )
    profile = _clean_museum_profile(body)
    if "hosts" in body:
        profile["hosts"] = _clean_museum_hosts(body.get("hosts"), museums, museum_id)
    with _museums_write_lock:
        target.update(profile)
        # "website" is what the records actually carry; "url" was in this list
        # without it, so editing a museum's website through the admin API was a
        # silent no-op.  tour_url points at that museum's audio tour, so a tour
        # is a property of the museum rather than a link hardcoded in a page.
        if "slug" in body:
            target["slug"] = _clean_museum_slug(body.get("slug"), museums, self_id=museum_id)
        # header_image_url points at an uploaded museum-page attachment, so the
        # image the landing view shows is the same file whose attachment record
        # carries its provenance.  The credit travels with it or it does not
        # ship: a photograph without its credit is a rights problem.
        # header_image_alt describes the photograph for a screen reader; the
        # credit is provenance and does not do that job.
        for field in ("name", "designation", "location", "url", "website",
                      "tour_url", "description",
                      "header_image_url", "header_image_credit",
                      "header_image_alt"):
            if field in body:
                value = (body[field] or "").strip()
                if field in ("website", "url", "tour_url", "header_image_url") and value:
                    # Same rule as every other stored link: only http(s), and a
                    # site-relative path for a tour we host ourselves.
                    if not (_SAFE_LINK_SCHEME_RE.match(value) or value.startswith("/")):
                        raise HTTPException(
                            status_code=400,
                            detail=f"{field} must start with http://, https://, or /",
                        )
                target[field] = value
        _save_museums()
    return {"status": "updated", "museum": target}


@app.delete("/admin/museums/{museum_id}")
def delete_museum(museum_id: int):
    museums = _load_museums()
    original_len = len(museums)
    museums[:] = [m for m in museums if int(m.get("id") or 0) != museum_id]
    if len(museums) == original_len:
        raise HTTPException(status_code=404, detail="Museum not found")
    with _museums_write_lock:
        _save_museums()
    return {"status": "deleted", "museum_id": museum_id}


# ------------------------------------------------------------
# Museum sub-pages (managed by museum admin)
# ------------------------------------------------------------

_MUSEUM_PAGES_PATH = _editable_corpus_path("museum_pages.jsonl")
_MUSEUM_UPLOADS_DIR = _editable_corpus_dir("museum_uploads")
# Images are allowed so a page can carry a header photograph in its content;
# the attachment record is what keeps the credit and the file together.
# No .html, .htm or .svg: uploads are served from the site's own origin, so a
# file that can carry script would run as submarinedocent.org for anyone who
# opened it.  Removed 3 October 2026, before any museum gets its own login.
_MUSEUM_UPLOAD_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_MUSEUM_UPLOAD_ALLOWED_EXTS = _MUSEUM_UPLOAD_IMAGE_EXTS | {
    ".doc", ".docx",
    ".xls", ".xlsx",
    ".ppt", ".pptx",
    ".pdf", ".txt", ".md", ".rtf", ".odt",
}
_MUSEUM_UPLOAD_MAX_BYTES = 25 * 1024 * 1024  # 25 MB per file
_museum_pages_cache: list | None = None
_museum_pages_write_lock = threading.Lock()

# Extensions a browser may treat as active content.  Refused at upload, and
# refused again when served in case such a file is already on the disk.
_UPLOAD_ACTIVE_EXTS = (".html", ".htm", ".xhtml", ".svg", ".svgz", ".xml", ".js", ".mjs")


class _InertUploadFiles(StaticFiles):
    """Serves uploads so that nothing in them can run as the site.

    Active types are not served at all; everything else goes out with
    nosniff, so a mislabelled file is not guessed into HTML, and a sandbox
    policy, so even a file a browser renders gets no script and no origin.
    """

    async def get_response(self, path, scope):
        if str(path).lower().endswith(_UPLOAD_ACTIVE_EXTS):
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
        return response


os.makedirs(_MUSEUM_UPLOADS_DIR, exist_ok=True)
app.mount(
    "/museum_uploads",
    _InertUploadFiles(directory=_MUSEUM_UPLOADS_DIR),
    name="museum_uploads",
)

# ── FAQ answer attachments (images + documents embedded in FAQ answers) ──────
_FAQ_UPLOADS_DIR = _editable_corpus_dir("faq_uploads")
_FAQ_UPLOAD_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}   # no .svg: see _UPLOAD_ACTIVE_EXTS
_FAQ_UPLOAD_ALLOWED_EXTS = _FAQ_UPLOAD_IMAGE_EXTS | {
    ".pdf", ".txt", ".md", ".rtf",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt",
}
_FAQ_UPLOAD_MAX_BYTES = 25 * 1024 * 1024  # 25 MB per file

os.makedirs(_FAQ_UPLOADS_DIR, exist_ok=True)
app.mount(
    "/faq_uploads",
    _InertUploadFiles(directory=_FAQ_UPLOADS_DIR),
    name="faq_uploads",
)


@app.post("/admin/faq-uploads")
async def upload_faq_attachment(file: UploadFile = File(...)):
    """Store a file referenced from a FAQ answer and return its public URL."""
    orig_name = _sanitize_upload_name(file.filename or "")
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in _FAQ_UPLOAD_ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail=f"File type {ext or '(none)'} is not allowed")

    stored_name = f"{uuid.uuid4().hex[:8]}_{orig_name}"
    dest_path = os.path.join(_FAQ_UPLOADS_DIR, stored_name)

    total = 0
    try:
        with open(dest_path, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _FAQ_UPLOAD_MAX_BYTES:
                    out.close()
                    os.remove(dest_path)
                    raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")
                out.write(chunk)
    finally:
        await file.close()

    result = {
        "status": "uploaded",
        "filename": orig_name,
        "url": f"/faq_uploads/{stored_name}",
        "content_type": file.content_type or "application/octet-stream",
        "size": total,
        "is_image": ext in _FAQ_UPLOAD_IMAGE_EXTS,
    }

    # Word documents: convert to inline HTML so the content lands in the answer
    # body. Falls back to a download link if conversion fails or mammoth is absent.
    if ext == ".docx":
        try:
            import mammoth
            with open(dest_path, "rb") as docx_in:
                conversion = mammoth.convert_to_html(docx_in)
            html_out = (conversion.value or "").strip()
            if html_out:
                result["is_docx"] = True
                result["html"] = html_out
        except Exception as e:
            print(f"[faq-upload] docx conversion failed for {orig_name}: {e}")

    return result


def _load_museum_pages() -> list:
    global _museum_pages_cache
    if _museum_pages_cache is not None:
        return _museum_pages_cache
    pages = []
    if os.path.exists(_MUSEUM_PAGES_PATH):
        with open(_MUSEUM_PAGES_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        pages.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    _museum_pages_cache = pages
    return pages


def _save_museum_pages() -> None:
    pages = _load_museum_pages()
    os.makedirs(os.path.dirname(_MUSEUM_PAGES_PATH), exist_ok=True)
    with open(_MUSEUM_PAGES_PATH, "w", encoding="utf-8") as f:
        for entry in pages:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _next_museum_page_id(pages: list) -> int:
    existing = [int(p.get("id") or 0) for p in pages]
    return (max(existing) + 1) if existing else 1


def _museum_exists(museum_id: int) -> bool:
    return any(int(m.get("id") or 0) == museum_id for m in _load_museums())


@app.get("/api/museums/{museum_id}/pages")
def get_museum_pages(museum_id: int):
    if not _museum_exists(museum_id):
        raise HTTPException(status_code=404, detail="Museum not found")
    return [p for p in _load_museum_pages() if int(p.get("museum_id") or 0) == museum_id]


def _coerce_parent_id(value, museum_id: int, pages: list, self_id: int | None = None) -> int | None:
    if value in (None, "", 0, "0"):
        return None
    try:
        parent_id = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="parent_page_id must be an integer or null")
    parent = next((p for p in pages if int(p.get("id") or 0) == parent_id), None)
    if parent is None:
        raise HTTPException(status_code=404, detail="Parent page not found")
    if int(parent.get("museum_id") or 0) != museum_id:
        raise HTTPException(status_code=400, detail="Parent page belongs to a different museum")
    if self_id is not None:
        ancestor = parent
        while ancestor is not None:
            if int(ancestor.get("id") or 0) == self_id:
                raise HTTPException(status_code=400, detail="Cannot set parent to self or a descendant")
            pid = ancestor.get("parent_page_id")
            ancestor = next((p for p in pages if int(p.get("id") or 0) == (pid or 0)), None) if pid else None
    return parent_id


@app.post("/admin/museum_pages")
async def create_museum_page(request: Request):
    body = await request.json()
    try:
        museum_id = int(body.get("museum_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="museum_id is required")
    if not _museum_exists(museum_id):
        raise HTTPException(status_code=404, detail="Museum not found")
    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    pages = _load_museum_pages()
    parent_page_id = _coerce_parent_id(body.get("parent_page_id"), museum_id, pages)
    new_entry = {
        "id": _next_museum_page_id(pages),
        "museum_id": museum_id,
        "parent_page_id": parent_page_id,
        "title": title,
        "description": (body.get("description") or "").strip(),
        "is_faq": bool(body.get("is_faq")),
        "content": (body.get("content") or "").strip(),
        "attachments": [],
    }
    with _museum_pages_write_lock:
        pages.append(new_entry)
        _save_museum_pages()
    return {"status": "created", "page": new_entry}


@app.put("/admin/museum_pages/{page_id}")
async def update_museum_page(page_id: int, request: Request):
    pages = _load_museum_pages()
    target = next((p for p in pages if int(p.get("id") or 0) == page_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Page not found")
    body = await request.json()
    with _museum_pages_write_lock:
        if "title" in body:
            target["title"] = (body["title"] or "").strip()
        if "description" in body:
            target["description"] = (body["description"] or "").strip()
        if "is_faq" in body:
            target["is_faq"] = bool(body["is_faq"])
        if "content" in body:
            target["content"] = (body["content"] or "").strip()
        if "parent_page_id" in body:
            target["parent_page_id"] = _coerce_parent_id(
                body["parent_page_id"], int(target["museum_id"]), pages, self_id=page_id
            )
        _save_museum_pages()
    return {"status": "updated", "page": target}


@app.delete("/admin/museum_pages/{page_id}")
def delete_museum_page(page_id: int):
    pages = _load_museum_pages()
    to_delete = {page_id}
    changed = True
    while changed:
        changed = False
        for p in pages:
            pid = int(p.get("id") or 0)
            parent = p.get("parent_page_id")
            if parent and int(parent) in to_delete and pid not in to_delete:
                to_delete.add(pid)
                changed = True
    original_len = len(pages)
    pages[:] = [p for p in pages if int(p.get("id") or 0) not in to_delete]
    if len(pages) == original_len:
        raise HTTPException(status_code=404, detail="Page not found")
    with _museum_pages_write_lock:
        _save_museum_pages()
    for pid in to_delete:
        shutil.rmtree(os.path.join(_MUSEUM_UPLOADS_DIR, str(pid)), ignore_errors=True)
    return {"status": "deleted", "page_ids": sorted(to_delete)}


def _sanitize_upload_name(name: str) -> str:
    stem, ext = os.path.splitext(os.path.basename(name or ""))
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "file"
    return (stem + ext.lower())[:120]


def _next_attachment_id(attachments: list) -> int:
    existing = [int(a.get("id") or 0) for a in attachments]
    return (max(existing) + 1) if existing else 1


@app.post("/admin/museum_pages/{page_id}/uploads")
async def upload_museum_page_attachment(page_id: int, file: UploadFile = File(...)):
    pages = _load_museum_pages()
    target = next((p for p in pages if int(p.get("id") or 0) == page_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Page not found")

    orig_name = _sanitize_upload_name(file.filename or "")
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in _MUSEUM_UPLOAD_ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail=f"File type {ext or '(none)'} is not allowed")

    page_dir = os.path.join(_MUSEUM_UPLOADS_DIR, str(page_id))
    os.makedirs(page_dir, exist_ok=True)

    attachments = list(target.get("attachments") or [])
    attachment_id = _next_attachment_id(attachments)
    stored_name = f"{attachment_id}_{orig_name}"
    dest_path = os.path.join(page_dir, stored_name)

    total = 0
    try:
        with open(dest_path, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MUSEUM_UPLOAD_MAX_BYTES:
                    out.close()
                    os.remove(dest_path)
                    raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")
                out.write(chunk)
    finally:
        await file.close()

    entry = {
        "id": attachment_id,
        "filename": orig_name,
        "stored_name": stored_name,
        "content_type": file.content_type or "application/octet-stream",
        "size": total,
        "url": f"/museum_uploads/{page_id}/{stored_name}",
    }
    with _museum_pages_write_lock:
        attachments.append(entry)
        target["attachments"] = attachments
        _save_museum_pages()
    return {"status": "uploaded", "attachment": entry}


@app.delete("/admin/museum_pages/{page_id}/uploads/{attachment_id}")
def delete_museum_page_attachment(page_id: int, attachment_id: int):
    pages = _load_museum_pages()
    target = next((p for p in pages if int(p.get("id") or 0) == page_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Page not found")
    attachments = list(target.get("attachments") or [])
    match = next((a for a in attachments if int(a.get("id") or 0) == attachment_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail="Attachment not found")
    stored = match.get("stored_name")
    if stored:
        try:
            os.remove(os.path.join(_MUSEUM_UPLOADS_DIR, str(page_id), stored))
        except FileNotFoundError:
            pass
    with _museum_pages_write_lock:
        target["attachments"] = [a for a in attachments if int(a.get("id") or 0) != attachment_id]
        _save_museum_pages()
    return {"status": "deleted", "attachment_id": attachment_id}


# ------------------------------------------------------------
# Feedback endpoint
# ------------------------------------------------------------

# Visitor ratings and contact-form messages.  On the persistent disk, like the
# question log (30 October 2026): in the app directory every deploy erased it,
# and feedback present in the 2 to 5 October backups was gone by the next.
# No seed: this is private visitor data and has no copy in corpora/.
FEEDBACK_PATH = (
    os.path.join(_RENDER_DATA_DIR, "feedback.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "feedback.jsonl")
)

@app.post("/feedback")
def receive_feedback(request: Request, payload: dict):
    import datetime
    source = str(payload.get("source") or "tour").strip()[:20]
    if source == "contact":
        _rate_check(request, "message", RATE_DETAIL_MESSAGE)
        # The page stops at 4,000 characters, so a longer message did not come
        # from it.  Refused, not cut: the sender is told and nothing is lost
        # silently.
        if len(str(payload.get("message") or "").strip()) > FEEDBACK_MAX["message"]:
            raise HTTPException(status_code=413, detail="That message is too long.")
    else:
        _rate_check(request, "rating", RATE_DETAIL_RATING)

    def field(name: str) -> str:
        return str(payload.get(name) or "").strip()[:FEEDBACK_MAX[name]]

    rating = payload.get("rating")
    entry = {
        "ts": datetime.datetime.utcnow().isoformat() + "Z",
        "source": source,                         # "tour" | "contact"
        "question": field("question"),
        "answer": field("answer"),
        "rating": rating if rating in ("up", "down", None) else None,
        "comment": field("comment"),
    }
    if source == "contact":
        # Free-form visitor message from the public contact form.
        entry["name"] = field("name")
        entry["email"] = field("email")
        entry["message"] = field("message")
    try:
        with open(FEEDBACK_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[feedback] write error: {e}")
    if source == "contact":
        print(f"[feedback] contact from {entry.get('email') or 'anon'}: {entry['message'][:80]}")
        # Kept above; now someone is told.  Storing a message without telling
        # anyone is not enough (Irving, 31 October 2026).  The visitor's answer
        # does not depend on the email: the message is already kept.
        reason = _notify_historian(
            "submarinedocent.org contact form",
            f"Name: {entry['name'] or '(not given)'}\n"
            f"Email: {entry['email'] or '(not given)'}\n\n"
            f"Message:\n{entry['message']}",
            reply_to=entry["email"],
        )
        if reason:
            _record_unsent("contact_form", reason, entry)
    else:
        print(f"[feedback] {entry['rating']} — {entry['question'][:80]}")
    return {"status": "ok"}


@app.get("/feedback/list")
def list_feedback():
    """Return all feedback entries, newest first. Admin use only."""
    if not os.path.exists(FEEDBACK_PATH):
        return []
    entries = []
    with open(FEEDBACK_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except Exception:
                    pass
    entries.reverse()
    return entries


# ------------------------------------------------------------
# Admin: Whisper domain vocabulary prompt
# ------------------------------------------------------------

@app.get("/admin/whisper-prompt")
def get_whisper_prompt():
    return {"prompt": _WHISPER_PROMPT}


@app.put("/admin/whisper-prompt")
async def update_whisper_prompt(request: Request):
    global _WHISPER_PROMPT
    payload = await request.json()
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt must not be empty")
    with _whisper_prompt_lock:
        with open(_WHISPER_PROMPT_PATH, "w", encoding="utf-8") as f:
            f.write(prompt)
        _WHISPER_PROMPT = prompt
    return {"status": "updated"}


# ------------------------------------------------------------
# API endpoint
# ------------------------------------------------------------

@app.get("/admin/manual-search")
def admin_manual_search(q: str = "", k: int = 10):
    """Search the 1946 Fleet Type Submarine manual, for docents writing answers.

    The manual stopped answering visitors on 20 December 2026; this keeps it
    searchable for admins.  Read-only.
    """
    q = q.strip()[:500]
    if not q:
        raise HTTPException(status_code=400, detail="q is required")
    hits = retrieve(question_text=q, compartment_id="", top_k=max(1, min(int(k), 50)), manual_only=True)
    return [{"chunk_id": ch.get("chunk_id"), "manual": ch.get("manual"), "score": round(score, 2),
             "text": chunk_display_text(ch)[:1200]} for score, ch, _ in hits]


@app.post("/ask")
def ask(request: Request, payload: dict):
    _rate_check(request, "ask", RATE_DETAIL_ASK)
    question = (payload.get("question_text") or "").strip()
    compartment = (payload.get("compartment_id") or "").strip()
    playhead_time_ms = int(payload.get("playhead_time_ms") or 0)
    museum_id = str(payload.get("museum_id") or "").strip()

    # A suggested-question balloon names the record it was written for.  The
    # answer then comes from that record, not from searching the balloon's
    # words: on 5 October 2026 "What ships did Pampanito sink?" was answered by
    # a record about Japanese submarines.  The record's own title is the
    # question synthesised against, the path the sweep and opening tests check,
    # so the visitor gets the record's full opening.  An id that is not an
    # answerable record (deleted, or a draft) falls back to an ordinary search.
    faq_id = str(payload.get("faq_id") or "").strip()
    pinned = next((c for c in FAQ if c.get("chunk_id") == faq_id), None) if faq_id else None
    # The visitor log records how the question arrived: "click" when the page
    # sent a record id (a balloon, a museum chip, a suggestion after a short
    # question), "typed" otherwise.  Before 22 October 2026 a balloon click and
    # the same words typed were indistinguishable in the log.  Keyed on the id
    # being sent, not on it being valid, so a stale balloon still reads as a click.
    via = "click" if faq_id else "typed"
    # One or two words: ask for a full question, offering the records those
    # words best match.  Each suggestion names its record, like a balloon.
    if pinned is None and SHORT_QUERY_PROMPT and _is_short_query(question):
        hits = retrieve(question_text=question, compartment_id=compartment,
                        playhead_time_ms=playhead_time_ms, top_k=8, museum_id=museum_id)
        suggestions = []
        for _, ch, _ in hits:
            cid = str(ch.get("chunk_id") or "")
            if cid.startswith(("faq_", "fix_")) and ch.get("title") and len(suggestions) < 3:
                suggestions.append({"q": ch["title"], "faq": cid})
        if request.headers.get("x-subdocent-test") != "1":
            _append_ask_log(question, "short_query", museum_id, {"via": via})
        return {
            "answer_mode": payload.get("answer_mode", "standard") or "standard",
            "answer_short": SHORT_QUERY_ANSWER if suggestions else SHORT_QUERY_ANSWER_ALONE,
            "answer_deep": None,
            "what_you_are_seeing": None,
            "citations": [],
            "followups": [],
            "suggestions": suggestions,
            "refusal": {"is_refusal": False, "reason": "short_query"},
        }

    diag: Dict[str, Any] = {}
    if pinned is not None:
        hits = [(1.0, pinned, "dieselsubs_faq")]
        synth_question = pinned.get("title") or question
    else:
        hits = retrieve(
            question_text=question,
            compartment_id=compartment,
            playhead_time_ms=playhead_time_ms,
            top_k=8,
            museum_id=museum_id,
            diag=diag,
        )
        synth_question = _question_part(question)

    # Every way of not answering gives the visitor one message, FALLBACK_ANSWER,
    # which the Ask page also plays as nothits.mp3 and follows with an offer to
    # pass the question on.  The log names it "fallback" with the reason:
    #   floor     the floor judged the nearest record not an answer
    #   no_match  nothing matched, or the only match could not answer
    #   manual    the 1946 manual ranked first (MANUAL_ANSWERS off)
    # Until 20 December 2026 a no_match showed "I don't have that detail..."
    # while the page played the fallback recording, and was logged "refusal".
    fallback_reason = None
    if diag:
        fallback_reason = "floor"
    elif not hits:
        fallback_reason = "no_match"
    else:
        if USE_LLM:
            # Later: replace synthesize_openai_stub with a real OpenAI call.
            result = synthesize_openai_stub(
                question_text=synth_question,
                hits=hits,
                compartment_id=compartment,
                playhead_time_ms=playhead_time_ms
            )
        else:
            result = synthesize_extractive(question_text=synth_question, hits=hits)
        cite = (result.get("citations") or [{}])[0]
        if (result.get("refusal") or {}).get("is_refusal"):
            fallback_reason = "no_match"
        elif (not MANUAL_ANSWERS and not result.get("faq_id")
              and cite.get("source_id") == "fleetsub_manual"):
            fallback_reason = "manual"
            diag = {"top_id": cite.get("chunk_id")}
    if fallback_reason:
        result = {
            "answer_mode": payload.get("answer_mode", "standard") or "standard",
            "answer_short": FALLBACK_ANSWER,
            "answer_deep": None,
            "what_you_are_seeing": None,
            "citations": [],
            "followups": [],
            "refusal": {"is_refusal": True, "reason": "fallback"},
        }

    if request.headers.get("x-subdocent-test") != "1":
        # Until 6 October 2026 any answer without an faq_id was logged as a
        # refusal, so answers quoted from the manual read as refusals.
        if fallback_reason:
            _append_ask_log(question, "fallback", museum_id,
                            {**diag, "reason": fallback_reason, "via": via})
        elif result.get("faq_id"):
            _append_ask_log(question, result.get("faq_id"), museum_id, {"via": via})
        else:
            # No record answered, so the text was assembled from the
            # question's words (a losses-report passage, a second source
            # appended) and cannot be rebuilt from an id later: keep what was
            # said.  A record's answer is its own text, the same for every
            # question, so those lines carry only the id.
            cite = (result.get("citations") or [{}])[0]
            _append_ask_log(question, None, museum_id, {"source_id": cite.get("chunk_id"), "via": via,
                                                        "answer": result.get("answer_short") or ""})
    # A museum-reviewed entry says so under its answer (decision 7).
    answered = result.get("faq_id")
    if answered:
        record = next((c for c in FAQ if c.get("chunk_id") == answered), None)
        if record and record.get("credit"):
            result["credit"] = record["credit"]
    speech = _speech_for(result)
    if speech:
        result["speech"] = speech
    return result


# The daily review reads the question log with its own key, not the admin
# password: a script holding it can read recent questions and nothing else.
# The key arrives in a header, never the query string, which proxies log.
ASKLOG_KEY = os.getenv("ASKLOG_KEY", "").strip()


@app.get("/asklog/recent")
def ask_log_recent(request: Request, date: Optional[str] = None):
    """Question-log lines dated today or yesterday (server date, UTC).

    The log keeps the day, not the time, so this is the last 24 hours and up
    to 24 more.  ?date=YYYY-MM-DD returns exactly that day instead, so a daily
    review that asks for the day before never reports a line twice.  Read-only.
    """
    import datetime
    import hmac
    if not ASKLOG_KEY:
        return JSONResponse({"detail": "Question-log access is disabled. Set ASKLOG_KEY to enable it."},
                            status_code=503, headers={"Cache-Control": "no-store"})
    given = request.headers.get("x-asklog-key", "")
    if not hmac.compare_digest(given.encode(), ASKLOG_KEY.encode()):
        return JSONResponse({"detail": "Wrong or missing X-AskLog-Key."}, status_code=401,
                            headers={"Cache-Control": "no-store"})
    if date is not None:
        try:
            day = datetime.date.fromisoformat(date)
        except ValueError:
            day = None
        if day is None or len(date) != 10:
            return JSONResponse({"detail": "date must be YYYY-MM-DD."}, status_code=400,
                                headers={"Cache-Control": "no-store"})
        since = until = day.isoformat()
    else:
        today = datetime.date.today()
        since, until = (today - datetime.timedelta(days=1)).isoformat(), today.isoformat()
    lines: List[Dict[str, Any]] = []
    if os.path.exists(ASK_LOG_PATH):
        with _ask_log_lock:
            raw_lines = open(ASK_LOG_PATH, "r", encoding="utf-8").read().splitlines()
        for raw in raw_lines:
            try:
                rec = json.loads(raw)
            except Exception:
                continue
            if since <= str(rec.get("date", "")) <= until:
                lines.append(rec)
    return JSONResponse({"from": since, "to": until, "count": len(lines), "entries": lines},
                        headers={"Cache-Control": "no-store"})


# ── Answer review ────────────────────────────────────────────────────────────
# The daily review of the question log posts what it found to
# /answer-review/items, and an admin applies fixes from
# web/edit_answer_review.html.  The review's key can only add items: it cannot
# read them, apply one or touch a record.  Everything else is under /admin/ and
# the admin password.
#
# One card per question, carrying every fix the review suggested for it.  An
# admin ticks the fixes to apply; the rest are recorded as not chosen.  An apply
# checks that the ticked fixes still fit, in order, each against the records as
# the ones before it leave them; measures in a separate process what every FAQ
# title, phrasing and golden question would answer after all of them
# (api/review_impact.py); writes only if nothing else moves or an admin
# overrides with initials; backs up the FAQ file first and keeps each changed
# record before and after, so the apply can be undone.
ANSWER_REVIEW_KEY = os.getenv("ANSWER_REVIEW_KEY", "").strip()
# Visitor questions: the persistent disk in production, the repo root locally,
# never corpora/ (refresh_seed.py's NEVER_SEED lists it too).
ANSWER_REVIEW_PATH = (
    os.path.join(_RENDER_DATA_DIR, "answer_review.jsonl")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "answer_review.jsonl")
)
# Named .jsonl.bak so refresh_seed.py, which matches .jsonl files by basename,
# can never mistake a backup for the corpus.
REVIEW_BACKUP_DIR = (
    os.path.join(_RENDER_DATA_DIR, "review_backups")
    if _persistent_disk_available
    else os.path.join(BASE_DIR, "review_backups")
)
REVIEW_BACKUPS_KEEP = 30
_answer_review_lock = threading.RLock()

_REVIEW_MAX_BODY = 200_000
_REVIEW_MAX_ITEMS = 50
_REVIEW_MAX_FIXES = 10
_REVIEW_MAX_CHARS = 2000
_REVIEW_MAX_WORDINGS = 20
_REVIEW_OUTCOMES = {"record", "manual", "fallback", "refusal", "short_query"}
_REVIEW_CATEGORIES = {"wrong_answer", "no_answer", "partial_answer", "typo", "wording", "factual"}
_REVIEW_FIX_TYPES = {"point_to_faq", "text_edit", "new_faq", "factual"}
# Fixes that change which answer a question gets.  They are alternatives: an
# apply takes at most one, chosen like a radio button, with none the default.
# Text edits are independent of them and of each other.
_REVIEW_ANSWER_FIXES = {"point_to_faq", "new_faq"}
# What a fix is, as opposed to what is said about it.  Two fixes with the same
# core are the same fix, whatever reason accompanies them.
_REVIEW_FIX_META = ("id", "status", "category", "reason", "original")
_REVIEW_HTML_RE = re.compile(r"<\s*[A-Za-z/!]")
_REVIEW_DRAFT_TEXT = "Answer to be written."
_REVIEW_CHECK_TIMEOUT = 900
# A check older than this was cut off, almost always by a restart.
_REVIEW_STALE_CHECK = 1800
_EM_DASH = "—"


class _ReviewError(ValueError):
    """An item or fix the review page cannot take, with the reason."""


def _review_now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())


def _review_norm(text: str) -> str:
    """A question compared without case, spacing or punctuation."""
    return " ".join(re.sub(r"[^\w\s']", " ", (text or "").lower()).split())


def _review_text(value: Any, field: str, required: bool = True, limit: int = _REVIEW_MAX_CHARS,
                 strip: bool = True, redact: bool = True) -> str:
    """Plain text within limits.  Questions and notes are redacted like the log;
    text quoted from a record is not, or it would stop matching the record."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise _ReviewError(f"{field} must be text")
    if strip:
        value = value.strip()
    if required and not value.strip():
        raise _ReviewError(f"{field} is required")
    if len(value) > limit:
        raise _ReviewError(f"{field} is longer than {limit} characters")
    if _REVIEW_HTML_RE.search(value):
        raise _ReviewError(f"{field} is plain text, no HTML")
    return _redact_contact(value) if redact else value


def _review_record(chunk_id: str, records: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    return next((e for e in (FAQ_ALL if records is None else records) if e.get("chunk_id") == chunk_id), None)


def _review_answerable_id(value: Any, field: str) -> str:
    chunk_id = _review_text(value, field, limit=80)
    if not chunk_id.startswith(_ANSWERABLE_FAQ_PREFIXES):
        raise _ReviewError(f"{field} must be a faq_ or fix_ record, not {chunk_id!r}")
    if _review_record(chunk_id) is None:
        raise _ReviewError(f"{chunk_id} does not exist")
    return chunk_id


def _review_quoted(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] touches quoted material: a block quote, a <q>,
    or a passage in curly or straight double quotes.  Quoted historical text
    keeps its original spelling, so no fix is applied inside it."""
    spans = [m.span() for m in re.finditer(r"<(blockquote|q)\b[^>]*>.*?</\1\s*>", text, re.S | re.I)]
    spans += [m.span() for m in re.finditer(r"“[^”]*”", text)]
    # Attribute values (href="...") are not quotations: blank the tags out
    # before pairing straight quotes, keeping every position where it was.
    masked = re.sub(r"<[^>]*>", lambda m: " " * len(m.group()), text)
    marks = [m.start() for m in re.finditer(r'"', masked)]
    spans += [(marks[i], marks[i + 1] + 1) for i in range(0, len(marks) - 1, 2)]
    return any(s < end and start < e for s, e in spans)


def _review_fix_core(fix: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in fix.items() if k not in _REVIEW_FIX_META}


def _review_fix_key(fix: Dict[str, Any]) -> str:
    return json.dumps(_review_fix_core(fix), sort_keys=True)


def _review_clean_fix(raw: Any, question: str) -> Dict[str, Any]:
    """A fix's core in its stored shape, or _ReviewError."""
    if not isinstance(raw, dict):
        raise _ReviewError("each fix must be an object")
    kind = raw.get("type")
    if kind not in _REVIEW_FIX_TYPES:
        raise _ReviewError(f"fix.type must be one of: {', '.join(sorted(_REVIEW_FIX_TYPES))}")
    if kind == "point_to_faq":
        return {"type": kind,
                "faq_id": _review_answerable_id(raw.get("faq_id"), "fix.faq_id"),
                "phrasing": _review_text(raw.get("phrasing") or question, "fix.phrasing",
                                         limit=PHRASING_MAX_CHARS)}
    if kind == "text_edit":
        field = raw.get("field") or "text"
        if field not in ("text", "title"):
            raise _ReviewError("fix.field must be text or title")
        old = _review_text(raw.get("old"), "fix.old", strip=False, redact=False)
        new = _review_text(raw.get("new"), "fix.new", required=field == "title",
                           strip=False, redact=False)
        if old == new:
            raise _ReviewError("fix.old and fix.new are the same")
        if _EM_DASH in new:
            raise _ReviewError("fix.new has an em dash; the site carries none")
        return {"type": kind, "faq_id": _review_answerable_id(raw.get("faq_id"), "fix.faq_id"),
                "field": field, "old": old, "new": new}
    if kind == "new_faq":
        title = _review_text(raw.get("title"), "fix.title", limit=300)
        if _EM_DASH in title:
            raise _ReviewError("fix.title has an em dash; the site carries none")
        category = _review_text(raw.get("category_title"), "fix.category_title", required=False, limit=200)
        if category and category not in _known_category_titles():
            raise _ReviewError(f"fix.category_title {category!r} is not a category")
        fix = {"type": kind, "title": title,
               "note": _review_text(raw.get("note"), "fix.note", required=False)}
        if category:
            fix["category_title"] = category
        return fix
    return {"type": kind,
            "faq_id": _review_answerable_id(raw.get("faq_id"), "fix.faq_id"),
            "quote": _review_text(raw.get("quote"), "fix.quote", strip=False, redact=False),
            "concern": _review_text(raw.get("concern"), "fix.concern"),
            "source": _review_text(raw.get("source"), "fix.source", required=False)}


def _review_clean_item(raw: Any) -> Dict[str, Any]:
    """An item's question and context; its fixes are cleaned one by one so a
    bad fix does not cost the item its good ones."""
    if not isinstance(raw, dict):
        raise _ReviewError("each item must be an object")
    question = _review_text(raw.get("question"), "question", limit=500)
    wordings = raw.get("wordings") or [question]
    if not isinstance(wordings, list) or len(wordings) > _REVIEW_MAX_WORDINGS:
        raise _ReviewError(f"wordings must be a list of at most {_REVIEW_MAX_WORDINGS}")
    wordings = list(dict.fromkeys(_review_text(w, "wordings[]", limit=500) for w in wordings))
    got = raw.get("got")
    if not isinstance(got, dict) or got.get("outcome") not in _REVIEW_OUTCOMES:
        raise _ReviewError(f"got.outcome must be one of: {', '.join(sorted(_REVIEW_OUTCOMES))}")
    got_clean = {"outcome": got["outcome"]}
    for field in ("faq_id", "source_id"):
        if got.get(field):
            got_clean[field] = _review_text(got.get(field), f"got.{field}", limit=80)
    fixes = raw.get("fixes")
    if not isinstance(fixes, list) or not 1 <= len(fixes) <= _REVIEW_MAX_FIXES:
        raise _ReviewError(f"fixes must be a list of 1 to {_REVIEW_MAX_FIXES}")
    return {"question": question, "wordings": wordings, "got": got_clean, "fixes": fixes}


def _review_clean_fix_entry(raw: Any, question: str) -> Dict[str, Any]:
    """A fix as the review sent it: its core, plus its own problem and Why."""
    if not isinstance(raw, dict):
        raise _ReviewError("each fix must be an object")
    category = raw.get("category")
    if category not in _REVIEW_CATEGORIES:
        raise _ReviewError(f"category must be one of: {', '.join(sorted(_REVIEW_CATEGORIES))}")
    fix = _review_clean_fix(raw, question)
    fix["category"] = category
    fix["reason"] = _review_text(raw.get("reason"), "reason", required=False)
    reason = _review_fits(fix)
    if reason:
        raise _ReviewError(reason)
    return fix


def _review_fits(fix: Dict[str, Any], records: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """Why the fix does not fit the records (the live ones, or a simulated
    copy), or None.  Never changes them."""
    records = FAQ_ALL if records is None else records
    kind = fix["type"]
    if kind == "new_faq":
        want = _review_norm(fix["title"])
        clash = next((e for e in records if _review_norm(e.get("title") or "") == want), None)
        return f"{clash['chunk_id']} already has this title" if clash else None
    rec = _review_record(fix["faq_id"], records)
    if rec is None:
        return f"{fix['faq_id']} no longer exists"
    if kind == "point_to_faq":
        have = list(rec.get("phrasings") or [])
        if len(have) >= PHRASINGS_MAX:
            return f"{fix['faq_id']} already has the most phrasings a record may carry ({PHRASINGS_MAX})"
        want = _review_norm(fix["phrasing"])
        for e in records:
            if not str(e.get("chunk_id", "")).startswith(_ANSWERABLE_FAQ_PREFIXES):
                continue
            for wording in [e.get("title") or ""] + _record_phrasings(e):
                if _review_norm(wording) == want:
                    return f"{e['chunk_id']} already carries this wording"
        return None
    value = rec.get(fix["field"] if kind == "text_edit" else "text") or ""
    old = fix["old"] if kind == "text_edit" else fix["quote"]
    count = value.count(old)
    if count == 0:
        return f"the text is no longer in {fix['faq_id']}"
    if kind == "factual":
        return None
    if count > 1:
        return f"the text appears {count} times in {fix['faq_id']}; make it unique"
    start = value.index(old)
    if fix["field"] == "title":
        want = _review_norm(value.replace(old, fix["new"], 1))
        clash = next((e for e in records if e is not rec and _review_norm(e.get("title") or "") == want), None)
        if clash:
            return f"{clash['chunk_id']} already has that title"
    if _review_quoted(value, start, start + len(old)):
        return ("the text is inside quoted material, which keeps its original spelling; "
                "list it for the maintainer instead")
    return None


def _review_draft_id(item_id: str, fix_id: str) -> str:
    return f"der_review_{item_id.split('_', 1)[-1]}_{fix_id}"


def _review_target_id(fix: Dict[str, Any], item_id: str) -> str:
    return _review_draft_id(item_id, fix["id"]) if fix["type"] == "new_faq" else fix["faq_id"]


def _review_simulate(fix: Dict[str, Any], records: List[Dict[str, Any]], item_id: str) -> None:
    """What _review_write would do, on a copy, for checking the next fix."""
    kind = fix["type"]
    if kind == "new_faq":
        records.append({"chunk_id": _review_draft_id(item_id, fix["id"]), "title": fix["title"]})
        return
    rec = _review_record(fix["faq_id"], records)
    if kind == "point_to_faq":
        rec["phrasings"] = list(rec.get("phrasings") or []) + [fix["phrasing"]]
    elif kind == "text_edit":
        rec[fix["field"]] = (rec.get(fix["field"]) or "").replace(fix["old"], fix["new"], 1)


def _review_fits_all(fixes: List[Dict[str, Any]], item_id: str) -> Optional[str]:
    """Why the fixes, applied in this order, do not fit, or None."""
    records = json.loads(json.dumps(FAQ_ALL))
    for n, fix in enumerate(fixes, 1):
        reason = _review_fits(fix, records)
        if reason:
            return f"fix {n} of {len(fixes)}: {reason}" if len(fixes) > 1 else reason
        _review_simulate(fix, records, item_id)
    return None


def _review_write(fix: Dict[str, Any], item_id: str) -> str:
    """Make one change through the editor's own save code; return the record id.

    api/review_impact.py calls this too, with the save held in memory, so the
    check measures exactly the change a real apply makes."""
    kind = fix["type"]
    if kind == "point_to_faq":
        rec = _review_record(fix["faq_id"])
        _update_faq_entry(fix["faq_id"], {"phrasings": list(rec.get("phrasings") or []) + [fix["phrasing"]]})
        return fix["faq_id"]
    if kind == "text_edit":
        rec = _review_record(fix["faq_id"])
        value = rec.get(fix["field"]) or ""
        _update_faq_entry(fix["faq_id"], {fix["field"]: value.replace(fix["old"], fix["new"], 1)})
        return fix["faq_id"]
    if kind == "new_faq":
        body = {"chunk_id": _review_draft_id(item_id, fix["id"]), "title": fix["title"],
                "text": _REVIEW_DRAFT_TEXT, "source": "answer_review",
                "review_for": "editor", "review_note": fix.get("note") or ""}
        if fix.get("category_title"):
            body["category"] = fix["category_title"]
        return _create_faq_entry(body)["chunk_id"]
    raise _ReviewError("a possible factual error has no Apply; it is for the editor")


def _review_copy(chunk_id: str) -> Optional[Dict[str, Any]]:
    rec = _review_record(chunk_id)
    return json.loads(json.dumps(rec)) if rec is not None else None


def _review_restore(changes: List[Dict[str, Any]], key: str) -> None:
    """Put each changed record back to changes[i][key] (None: remove it)."""
    with _faq_write_lock:
        for change in reversed(changes):
            at = next((n for n, e in enumerate(FAQ_ALL) if e.get("chunk_id") == change["chunk_id"]), None)
            want = change[key]
            if want is None:
                if at is not None:
                    FAQ_ALL.pop(at)
            elif at is None:
                FAQ_ALL.append(json.loads(json.dumps(want)))
            else:
                FAQ_ALL[at] = json.loads(json.dumps(want))
        _save_faq_corpus()


def _review_backup(tag: str) -> str:
    """Copy the FAQ corpus file aside before a change; keep the newest few."""
    os.makedirs(REVIEW_BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"dieselsubs_faq_corpus-{stamp}-{tag}.jsonl.bak"
    n = 2
    while os.path.exists(os.path.join(REVIEW_BACKUP_DIR, name)):
        name = f"dieselsubs_faq_corpus-{stamp}-{tag}-{n}.jsonl.bak"
        n += 1
    shutil.copy2(FAQ_PATH, os.path.join(REVIEW_BACKUP_DIR, name))
    kept = sorted((f for f in os.listdir(REVIEW_BACKUP_DIR) if f.endswith(".jsonl.bak")),
                  key=lambda f: os.path.getmtime(os.path.join(REVIEW_BACKUP_DIR, f)))
    for old in kept[:-REVIEW_BACKUPS_KEEP]:
        os.remove(os.path.join(REVIEW_BACKUP_DIR, old))
    return name


def _review_load() -> List[Dict[str, Any]]:
    if not os.path.exists(ANSWER_REVIEW_PATH):
        return []
    with open(ANSWER_REVIEW_PATH, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _review_save(items: List[Dict[str, Any]]) -> None:
    tmp = ANSWER_REVIEW_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(tmp, ANSWER_REVIEW_PATH)


def _review_update(item_id: str, change) -> Optional[Dict[str, Any]]:
    """Load, change one item in place with change(item), save; return it."""
    with _answer_review_lock:
        items = _review_load()
        item = next((i for i in items if i["id"] == item_id), None)
        if item is None:
            return None
        change(item)
        item["updated"] = _review_now()
        _review_save(items)
        return item


def _review_is_open(item: Dict[str, Any]) -> bool:
    """A card is open while a fix that can be applied is still open."""
    return any(f["status"] == "open" and f["type"] != "factual" for f in item["fixes"])


def _review_new_fix_id(item: Dict[str, Any]) -> str:
    return f"f{1 + max([int(f['id'][1:]) for f in item['fixes']] or [0])}"


@app.post("/answer-review/items")
async def answer_review_ingest(request: Request):
    """Add the daily review's findings.  Its key can do nothing else."""
    import datetime
    import hmac
    headers = {"Cache-Control": "no-store"}
    if not ANSWER_REVIEW_KEY:
        return JSONResponse({"detail": "Answer review intake is disabled. Set ANSWER_REVIEW_KEY to enable it."},
                            status_code=503, headers=headers)
    given = request.headers.get("x-review-key", "")
    if not hmac.compare_digest(given.encode(), ANSWER_REVIEW_KEY.encode()):
        return JSONResponse({"detail": "Wrong or missing X-Review-Key."}, status_code=401, headers=headers)
    raw = await request.body()
    if len(raw) > _REVIEW_MAX_BODY:
        return JSONResponse({"detail": f"body is larger than {_REVIEW_MAX_BODY} bytes"},
                            status_code=413, headers=headers)
    try:
        body = json.loads(raw)
    except ValueError:
        return JSONResponse({"detail": "body is not JSON"}, status_code=400, headers=headers)
    review_date = str((body or {}).get("review_date") or "") if isinstance(body, dict) else ""
    try:
        datetime.date.fromisoformat(review_date)
        if len(review_date) != 10:
            raise ValueError
    except ValueError:
        return JSONResponse({"detail": "review_date must be YYYY-MM-DD"}, status_code=400, headers=headers)
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _REVIEW_MAX_ITEMS:
        return JSONResponse({"detail": f"items must be a list of 1 to {_REVIEW_MAX_ITEMS}"},
                            status_code=400, headers=headers)
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    with _answer_review_lock:
        store = _review_load()
        for index, raw_item in enumerate(items):
            try:
                item = _review_clean_item(raw_item)
            except _ReviewError as exc:
                rejected.append({"index": index, "error": str(exc)})
                continue
            fixes = []
            for fix_index, raw_fix in enumerate(item["fixes"]):
                try:
                    fixes.append((fix_index, _review_clean_fix_entry(raw_fix, item["question"])))
                except _ReviewError as exc:
                    rejected.append({"index": index, "fix_index": fix_index, "error": str(exc)})
            if not fixes:
                continue
            same = [s for s in store if _review_norm(s["question"]) == _review_norm(item["question"])]
            card = next((s for s in same if any(f["status"] == "open" for f in s["fixes"])), None)
            # A fix an admin edited is still the review's fix: match either form.
            seen = {}
            for f in (f for s in same for f in s["fixes"]):
                seen[_review_fix_key(f)] = f
                if f.get("original"):
                    seen[_review_fix_key(f["original"])] = f
            fix_status = []
            fresh = []
            for fix_index, fix in fixes:
                earlier = seen.get(_review_fix_key(fix))
                if earlier is None:
                    fresh.append((fix_index, fix))
                elif earlier["status"] == "open":
                    fix_status.append({"fix_index": fix_index, "fix_id": earlier["id"], "status": "merged"})
                else:
                    fix_status.append({"fix_index": fix_index, "fix_id": earlier["id"],
                                       "status": "already_" + earlier["status"]})
            if card is None and fresh:
                card = {"id": "ar_" + secrets.token_hex(4), "question": item["question"],
                        "wordings": item["wordings"], "got": item["got"], "review_dates": [review_date],
                        "fixes": [], "created": _review_now(), "updated": _review_now(), "actions": []}
                store.append(card)
                status = "new"
            elif card is not None:
                status = "merged"
                if review_date not in card["review_dates"]:
                    card["review_dates"].append(review_date)
                card["wordings"] = list(dict.fromkeys(card["wordings"] + item["wordings"]))[:_REVIEW_MAX_WORDINGS]
                card["updated"] = _review_now()
            else:
                status = "nothing_new"
            for fix_index, fix in fresh:
                fix = dict(fix, id=_review_new_fix_id(card), status="open")
                card["fixes"].append(fix)
                fix_status.append({"fix_index": fix_index, "fix_id": fix["id"], "status": "new"})
            accepted.append({"index": index, "item_id": card["id"] if card else None, "status": status,
                             "fixes": sorted(fix_status, key=lambda f: f["fix_index"])})
        _review_save(store)
    return JSONResponse({"accepted": accepted, "rejected": rejected}, headers=headers)


def _review_ask_counts() -> Dict[Tuple[str, str], int]:
    """(normalised question, day) -> times asked, from the question log."""
    counts: Dict[Tuple[str, str], int] = {}
    if not os.path.exists(ASK_LOG_PATH):
        return counts
    with _ask_log_lock:
        lines = open(ASK_LOG_PATH, encoding="utf-8").read().splitlines()
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        key = (_review_norm(rec.get("q") or ""), str(rec.get("date") or ""))
        counts[key] = counts.get(key, 0) + 1
    return counts


def _review_plain(html_text: str) -> str:
    """Answer HTML as an editor reads it: paragraphs as blank lines, no tags."""
    text = re.sub(r"</p>\s*<p[^>]*>", "\n\n", html_text)
    text = re.sub(r"^[^<]*?>", "", text) if re.match(r"^[^<]*>", text) else text   # a tag cut at the start
    text = re.sub(r"<[^>]*$", "", text)                                            # a tag cut at the end
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _review_context(text: str, start: int, end: int, width: int = 160) -> Dict[str, Any]:
    """The passage around text[start:end], tags removed, with the span marked."""
    lo, hi = max(0, start - width), min(len(text), end + width)
    pre = ("..." if lo else "") + _review_plain(text[lo:start])
    mid = _review_plain(text[start:end])
    post = _review_plain(text[end:hi]) + ("..." if hi < len(text) else "")
    return {"text": pre + mid + post, "mark": [len(pre), len(pre) + len(mid)]}


def _review_fix_view(item: Dict[str, Any], fix: Dict[str, Any]) -> Dict[str, Any]:
    view = dict(fix)
    if fix.get("faq_id") and _review_record(fix["faq_id"]):
        view["target_title"] = _review_record(fix["faq_id"]).get("title")
    if fix["status"] == "open" and fix["type"] != "factual":
        view["fits"] = _review_fits(fix)
    if fix["type"] == "text_edit" and _review_record(fix["faq_id"]):
        value = _review_record(fix["faq_id"]).get(fix["field"]) or ""
        at = value.find(fix["old"])
        if at >= 0:
            after = value[:at] + fix["new"] + value[at + len(fix["old"]):]
            view["before"] = _review_context(value, at, at + len(fix["old"]))
            view["after"] = _review_context(after, at, at + len(fix["new"]))
    if fix["type"] == "new_faq" and fix["status"] == "applied":
        chunk_id = _review_draft_id(item["id"], fix["id"])
        draft = _review_record(chunk_id)
        view["draft"] = {"chunk_id": chunk_id, "exists": draft is not None,
                         "written": bool(draft) and (draft.get("text") or "").strip() != _REVIEW_DRAFT_TEXT}
    return view


def _review_view(item: Dict[str, Any], counts: Dict[Tuple[str, str], int]) -> Dict[str, Any]:
    """A card as the page shows it, with everything looked up fresh."""
    view = dict(item)
    wordings = {_review_norm(w) for w in item["wordings"]}
    latest = max(item["review_dates"])
    view["asked"] = {"date": latest,
                     "on_date": sum(n for (q, d), n in counts.items() if q in wordings and d == latest),
                     "total": sum(n for (q, d), n in counts.items() if q in wordings)}
    got_id = item["got"].get("faq_id")
    if got_id and _review_record(got_id):
        view["got_title"] = _review_record(got_id).get("title")
    view["fixes"] = [_review_fix_view(item, f) for f in item["fixes"]]
    view["open"] = _review_is_open(item)
    view["for_editor"] = any(
        (f["type"] == "factual" and f["status"] == "open")
        or ("draft" in f and f["draft"]["exists"] and not f["draft"]["written"]) for f in view["fixes"])
    check = item.get("check") or {}
    if check.get("state") == "checking" and time.time() - check.get("started_epoch", 0) > _REVIEW_STALE_CHECK:
        view["check"] = dict(check, state="failed", error="The check was cut off, probably by a restart. Apply again.")
    return view


def _review_undoable(item: Dict[str, Any]) -> Optional[int]:
    """Index of the apply Undo would reverse: the card's last, if not undone."""
    for n in range(len(item.get("actions") or []) - 1, -1, -1):
        action = item["actions"][n]
        if action["action"] == "undone":
            return None
        if action["action"] == "applied":
            return n
    return None


@app.get("/admin/answer-review")
def answer_review_list():
    with _answer_review_lock:
        items = _review_load()
    counts = _review_ask_counts()
    views = [_review_view(i, counts) for i in items]
    history = []
    for item, view in zip(items, views):
        undo_at = _review_undoable(item)
        for n, action in enumerate(item.get("actions") or []):
            history.append(dict(action, item_id=item["id"], question=item["question"], can_undo=n == undo_at))
    history.sort(key=lambda a: a["at"], reverse=True)
    return JSONResponse({
        "open": [v for v in views if v["open"]],
        "editor": [v for v in views if v["for_editor"]],
        "history": history,
        "backups_dir": REVIEW_BACKUP_DIR,
    }, headers={"Cache-Control": "no-store"})


async def _review_body(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


def _review_by(body: Dict[str, Any], required: bool = False) -> str:
    try:
        return _review_text(body.get("by"), "initials", required=required, limit=20)
    except _ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _review_get(item_id: str) -> Dict[str, Any]:
    with _answer_review_lock:
        item = next((i for i in _review_load() if i["id"] == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"{item_id} not found")
    return item


def _review_run_check(item: Dict[str, Any], fixes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What every FAQ title, phrasing and golden question answers before and
    after the fixes, measured by api/review_impact.py in its own process, so
    the live corpus is never touched while it runs."""
    import subprocess
    import sys
    import tempfile
    with tempfile.TemporaryDirectory(prefix="review-check-") as tmp:
        job, out = os.path.join(tmp, "job.json"), os.path.join(tmp, "out.json")
        with open(job, "w", encoding="utf-8") as fh:
            json.dump({"fixes": fixes, "item_id": item["id"], "wordings": item["wordings"],
                       "faq_path": FAQ_PATH}, fh)
        proc = subprocess.run([sys.executable, "-m", "api.review_impact", job, out],
                              cwd=BASE_DIR, env=dict(os.environ, GROQ_API_KEY=""),
                              capture_output=True, text=True, timeout=_REVIEW_CHECK_TIMEOUT)
        if proc.returncode or not os.path.exists(out):
            raise RuntimeError("the check failed: " + (proc.stderr or proc.stdout or "").strip()[-600:])
        with open(out, encoding="utf-8") as fh:
            return json.load(fh)


def _review_apply_job(item_id: str, fixes: List[Dict[str, Any]], by: str, override: bool,
                      edited: Dict[str, Any]) -> None:
    started, started_at = time.time(), _review_now()
    fix_ids = [f["id"] for f in fixes]

    def set_check(**state):
        state.update(started=started_at, started_epoch=started, fix_ids=fix_ids, fixes=fixes)
        _review_update(item_id, lambda i: i.__setitem__("check", state))

    try:
        reason = _review_fits_all(fixes, item_id)
        if reason:
            return set_check(state="no_longer_fits", reason=reason)
        targets = list(dict.fromkeys(_review_target_id(f, item_id) for f in fixes))
        seen_before = {t: _review_copy(t) for t in targets}
        item = _review_get(item_id)
        if all(f["type"] == "new_faq" for f in fixes):
            result = {"checked": 0, "moved": [], "targets": [],
                      "note": "A draft never answers visitors, so no answer can move."}
        else:
            result = _review_run_check(item, fixes)
        clean = not result["moved"] and all(t["ok"] for t in result.get("targets") or [])
        if not clean and not override:
            return set_check(state="moves", result=result)
        with _answer_review_lock:
            reason = _review_fits_all(fixes, item_id)
            if reason:
                return set_check(state="no_longer_fits", reason=reason)
            changed = [t for t in targets if _review_copy(t) != seen_before[t]]
            if changed:
                return set_check(state="changed_during_check",
                                 reason=f"{', '.join(changed)} changed while the check ran. Apply again.")
            backup = _review_backup(item_id)
            changes = [{"chunk_id": t, "before": seen_before[t], "after": None} for t in targets]
            try:
                for fix in fixes:
                    _review_write(fix, item_id)
            except Exception:
                _review_restore(changes, "before")
                raise
            for change in changes:
                change["after"] = _review_copy(change["chunk_id"])
            item = _review_get(item_id)
            unticked = [f for f in item["fixes"]
                        if f["status"] == "open" and f["type"] != "factual" and f["id"] not in fix_ids]
            # Choosing an answer fix decides against the other answer options,
            # so they close.  Text edits left unticked, and answer options when
            # None was chosen, stay open on the card for a later apply.
            answer_chosen = any(f["type"] in _REVIEW_ANSWER_FIXES for f in fixes)
            not_chosen = [f for f in unticked if answer_chosen and f["type"] in _REVIEW_ANSWER_FIXES]
            left_open = [f for f in unticked if f not in not_chosen]
            action = {"action": "applied", "at": _review_now(), "by": by,
                      "chosen": fixes, "not_chosen": not_chosen, "left_open": left_open,
                      "edited_from": edited,
                      # The answer fix picked, or "none" when the card offered
                      # some and none was picked; absent when it offered none.
                      **({"answer_fix": next((f["id"] for f in fixes if f["type"] in _REVIEW_ANSWER_FIXES), "none")}
                         if any(f["type"] in _REVIEW_ANSWER_FIXES for f in fixes + unticked) else {}),
                      "changes": changes, "backup": backup, "checked": result["checked"],
                      "moved": result["moved"], "targets": result.get("targets") or [],
                      "golden": result.get("golden"), "overridden": bool(not clean and override)}

            def applied(i):
                chosen = {f["id"]: f for f in fixes}
                closed = {f["id"] for f in not_chosen}
                for f in i["fixes"]:
                    if f["id"] in chosen:
                        f.update(chosen[f["id"]], status="applied")
                    elif f["id"] in closed and f["status"] == "open":
                        f["status"] = "not_chosen"
                i["check"] = {"state": "applied", "started": started_at, "finished": _review_now(),
                              "result": result, "fix_ids": fix_ids}
                i.setdefault("actions", []).append(action)
            _review_update(item_id, applied)
    except HTTPException as exc:
        set_check(state="failed", error=str(exc.detail))
    except Exception as exc:
        set_check(state="failed", error=str(exc))


@app.post("/admin/answer-review/{item_id}/apply")
async def answer_review_apply(item_id: str, request: Request):
    """Apply the ticked fixes of one card.

    {"by": initials, "fix_ids": ["f1", ...], "edits": {"f1": {...edited fix}},
     "override": bool}.  Fixes apply in the card's order.  Override is Apply
    anyway: only after a check found moves, only for the same fixes, and only
    with initials."""
    body = await _review_body(request)
    item = _review_get(item_id)
    check = item.get("check") or {}
    if check.get("state") == "checking" and time.time() - check.get("started_epoch", 0) <= _REVIEW_STALE_CHECK:
        raise HTTPException(status_code=409, detail="a check is already running for this card")
    override = bool(body.get("override"))
    by = _review_by(body, required=override)
    wanted = body.get("fix_ids")
    if not isinstance(wanted, list) or not wanted:
        raise HTTPException(status_code=400, detail="tick at least one fix")
    by_id = {f["id"]: f for f in item["fixes"]}
    for fix_id in wanted:
        fix = by_id.get(fix_id)
        if fix is None:
            raise HTTPException(status_code=400, detail=f"{fix_id} is not a fix on this card")
        if fix["type"] == "factual":
            raise HTTPException(status_code=400, detail="a possible factual error has no Apply; it is for the editor")
        if fix["status"] != "open":
            raise HTTPException(status_code=409, detail=f"{fix_id} is {fix['status']}, not open")
    if sum(1 for fix_id in wanted if by_id[fix_id]["type"] in _REVIEW_ANSWER_FIXES) > 1:
        raise HTTPException(status_code=400,
                            detail="choose one answer fix: point to a better FAQ or a new FAQ draft, not both")
    edits = body.get("edits") or {}
    if not isinstance(edits, dict):
        raise HTTPException(status_code=400, detail="edits must map fix ids to fixes")
    fixes, edited = [], {}
    for fix in item["fixes"]:
        if fix["id"] not in wanted:
            continue
        chosen = dict(fix)
        if fix["id"] in edits:
            try:
                core = _review_clean_fix(edits[fix["id"]], item["question"])
            except _ReviewError as exc:
                raise HTTPException(status_code=400, detail=f"{fix['id']}: {exc}")
            if core["type"] != fix["type"]:
                raise HTTPException(status_code=400, detail="Edit then apply keeps each fix's type")
            if core != _review_fix_core(fix):
                edited[fix["id"]] = _review_fix_core(fix)
                chosen = dict({k: v for k, v in fix.items() if k in _REVIEW_FIX_META}, **core)
                chosen.setdefault("original", _review_fix_core(fix))
        chosen.pop("status", None)
        fixes.append(chosen)
    if override and (check.get("state") != "moves" or check.get("fixes") != fixes):
        raise HTTPException(status_code=409, detail="Apply anyway follows a check that found moves, for the same fixes")
    state = {"state": "checking", "started": _review_now(), "started_epoch": time.time(),
             "fix_ids": [f["id"] for f in fixes], "fixes": fixes}
    _review_update(item_id, lambda i: i.__setitem__("check", state))
    threading.Thread(target=_review_apply_job, args=(item_id, fixes, by, override, edited),
                     name=f"answer-review-{item_id}", daemon=True).start()
    return JSONResponse({"status": "checking", "item_id": item_id}, status_code=202)


@app.post("/admin/answer-review/{item_id}/dismiss")
async def answer_review_dismiss(item_id: str, request: Request):
    """Dismiss the whole card: every fix still open on it."""
    body = await _review_body(request)
    item = _review_get(item_id)
    still_open = [f for f in item["fixes"] if f["status"] == "open"]
    if not still_open:
        raise HTTPException(status_code=409, detail=f"{item_id} has nothing open")
    try:
        reason = _review_text(body.get("reason"), "reason", limit=500)
    except _ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    action = {"action": "dismissed", "at": _review_now(), "by": _review_by(body), "reason": reason,
              "fixes": still_open}

    def dismissed(i):
        for f in i["fixes"]:
            if f["status"] == "open":
                f["status"] = "dismissed"
        i.pop("check", None)
        i.setdefault("actions", []).append(action)
    _review_update(item_id, dismissed)
    return {"status": "dismissed", "item_id": item_id}


@app.post("/admin/answer-review/{item_id}/fixes/{fix_id}/resolve")
async def answer_review_resolve(item_id: str, fix_id: str, request: Request):
    """A possible factual error, looked into by the editor."""
    body = await _review_body(request)
    item = _review_get(item_id)
    fix = next((f for f in item["fixes"] if f["id"] == fix_id), None)
    if fix is None or fix["type"] != "factual" or fix["status"] != "open":
        raise HTTPException(status_code=409, detail="only an open possible factual error can be resolved")
    try:
        note = _review_text(body.get("note"), "note", limit=1000)
    except _ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    action = {"action": "resolved", "at": _review_now(), "by": _review_by(body), "note": note, "fixes": [fix]}

    def resolved(i):
        next(f for f in i["fixes"] if f["id"] == fix_id)["status"] = "resolved"
        i.setdefault("actions", []).append(action)
    _review_update(item_id, resolved)
    return {"status": "resolved", "item_id": item_id, "fix_id": fix_id}


@app.post("/admin/answer-review/{item_id}/undo")
async def answer_review_undo(item_id: str, request: Request):
    """Put every record the card's last apply changed back as it was, if
    nobody has changed one since.  Its chosen and not-chosen fixes reopen;
    the ones it left open are open already."""
    body = await _review_body(request)
    by = _review_by(body)
    with _answer_review_lock:
        item = _review_get(item_id)
        at = _review_undoable(item)
        if at is None:
            raise HTTPException(status_code=409, detail=f"{item_id} has no apply to undo")
        last = item["actions"][at]
        for change in last["changes"]:
            if _review_copy(change["chunk_id"]) != change["after"]:
                why = ("no longer exists" if _review_record(change["chunk_id"]) is None
                       else "was accepted or edited since" if change["before"] is None else "was edited since")
                raise HTTPException(status_code=409,
                                    detail=f"{change['chunk_id']} {why}; undo it by hand in the FAQ editor")
        backup = _review_backup(item_id + "-undo")
        _review_restore(last["changes"], "before")
        reopened = {f["id"] for f in last["chosen"] + last["not_chosen"]}
        action = {"action": "undone", "at": _review_now(), "by": by, "backup": backup, "undid": last["at"],
                  "changes": [c["chunk_id"] for c in last["changes"]]}

        def undone(i):
            for f in i["fixes"]:
                if f["id"] in reopened:
                    f["status"] = "open"
            i.pop("check", None)
            i["actions"].append(action)
        _review_update(item_id, undone)
    return {"status": "undone", "item_id": item_id, "chunk_ids": [c["chunk_id"] for c in last["changes"]]}


@app.get("/admin/ask-log")
def download_ask_log():
    """Download the visitor question log. Main credential only."""
    if not os.path.exists(ASK_LOG_PATH):
        return Response(
            content="",
            media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="ask_log.jsonl"',
                     "Cache-Control": "no-store"},
        )
    with _ask_log_lock:
        content = open(ASK_LOG_PATH, "r", encoding="utf-8").read()
    return Response(
        content=content,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="ask_log.jsonl"',
                 "Cache-Control": "no-store"},
    )

# ── Museum export ────────────────────────────────────────────────────────────
# Everything about one museum's boat, as files the museum can read and reuse:
# the For Museums page promises "Everything about your boat can be exported
# whenever you ask" (Irving, 11 December 2026).  Admin only until a museum's
# own login exists (Part 6).  Not a filtered /admin/backup: that is the whole
# disk, visitor questions and every other museum included.
#
# Left out on purpose: who accepted an entry and the answer review's notes
# (internal working fields), and a video's rights_note and curator_note,
# which can name people and are never shown to visitors.
_EXPORT_FAQ_FIELDS = ("chunk_id", "title", "text", "category", "phrasings", "boat", "museum_id", "credit",
                      "original_source", "source", "era", "display_order", "related_links",
                      "video_id", "video_start", "video_caption")
_EXPORT_VIDEO_DROP = ("rights_note", "curator_note")
_UPLOAD_REF_RE = re.compile(r"/(museum_uploads|faq_uploads)/([0-9A-Za-z_.%-]+(?:/[0-9A-Za-z_.%-]+)?)")


def _export_upload_path(kind: str, rel: str) -> Optional[str]:
    """The file on disk for an upload URL, or None.  Never outside its folder."""
    from urllib.parse import unquote
    base = _MUSEUM_UPLOADS_DIR if kind == "museum_uploads" else _FAQ_UPLOADS_DIR
    full = os.path.realpath(os.path.join(base, unquote(rel)))
    if not full.startswith(os.path.realpath(base) + os.sep) or not os.path.isfile(full):
        return None
    return full


def _museum_export_html(museum: Dict[str, Any], pages: list, faqs: list, videos: list) -> str:
    """One readable page: the profile, the pages, the entries and the videos.
    Links to uploads point into the zip's uploads/ folder."""
    e = html.escape

    def local(text: str) -> str:
        return _UPLOAD_REF_RE.sub(lambda m: f"uploads/{m.group(1)}/{m.group(2)}", text or "")

    def paras(text: str) -> str:
        return "".join(f"<p>{e(p.strip())}</p>" for p in re.split(r"\n\s*\n", text or "") if p.strip())

    name = museum.get("name") or f"Museum {museum.get('id')}"
    out = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(name)}: export</title>
<style>body {{ font: 16px/1.6 Georgia, serif; color: #111; max-width: 780px; margin: 32px auto; padding: 0 16px; }}
h1, h2, h3 {{ font-family: -apple-system, "Segoe UI", Arial, sans-serif; }} h2 {{ border-bottom: 1px solid #ccc; margin-top: 40px; }}
.meta {{ color: #555; font-size: 14px; }} .page {{ border: 1px solid #ddd; border-radius: 8px; padding: 4px 16px; margin: 16px 0; }}
img {{ max-width: 100%; }} dt {{ font-weight: bold; margin-top: 8px; }}</style></head><body>
<h1>{e(name)}{" (" + e(museum.get("hull_number")) + ")" if museum.get("hull_number") else ""}</h1>
<p class="meta">Exported from submarinedocent.org on {e(_date.today().isoformat())}. The same content is in the JSON
files beside this page. See README.txt for what each file holds and how the text is licensed.</p>"""]
    if museum.get("tagline"):
        out.append(f"<p><em>{e(museum['tagline'])}</em></p>")
    if museum.get("header_image_url"):
        out.append(f'<figure><img src="{e(local(museum["header_image_url"]))}" alt="{e(museum.get("header_image_alt") or name)}">'
                   f'<figcaption class="meta">{e(museum.get("header_image_credit") or "")}</figcaption></figure>')
    for field, title in (("about", "The boat"), ("museum_text", "The museum")):
        if museum.get(field):
            out.append(f"<h2>{title}</h2>{paras(museum[field])}")
    if museum.get("patrols"):
        out.append("<h2>Patrols</h2><dl>")
        for p in museum["patrols"]:
            out.append(f"<dt>{e(p.get('label', ''))}{', ' + e(p['dates']) if p.get('dates') else ''}</dt>"
                       f"<dd>{e(p.get('area', ''))}{'. ' if p.get('area') and p.get('result') else ''}{e(p.get('result', ''))}</dd>")
        out.append("</dl>")
        srcs = museum.get("patrols_sources") or []
        if srcs:
            out.append("<p class=meta>Sources: " + "; ".join(e(x.get("label", "")) + (f" ({e(x['url'])})" if x.get("url") else "")
                                                        for x in srcs) + "</p>")
    if museum.get("highlights"):
        out.append("<h2>Highlights</h2>")
        for h in museum["highlights"]:
            out.append(f"<h3>{e(h.get('title', ''))}</h3>{paras(h.get('text', ''))}")
    if pages:
        out.append("<h2>Pages</h2>")
        for pg in pages:
            # Page content is HTML written in the editor: kept as written.
            out.append(f'<div class="page"><h3>{e(pg.get("title", ""))}</h3>'
                       f'{"<p class=meta>" + e(pg["description"]) + "</p>" if pg.get("description") else ""}'
                       f'{local(pg.get("content", ""))}')
            for a in pg.get("attachments") or []:
                out.append(f'<p class="meta">Attachment: <a href="{e(local(a.get("url", "")))}">{e(a.get("filename", ""))}</a></p>')
            out.append("</div>")
    if faqs:
        out.append(f"<h2>Questions and answers ({len(faqs)})</h2>")
        for f in faqs:
            status = "" if f["status"] == "accepted" else " <span class=meta>(draft, not yet shown to visitors)</span>"
            out.append(f"<h3>{e(f.get('title', ''))}{status}</h3>{local(f.get('text', ''))}")
            if f.get("credit"):
                out.append(f"<p class=meta>{e(f['credit'])}</p>")
            src = f.get("original_source") or f.get("source")
            if src:
                out.append(f"<p class=meta>Source: {e(src)}</p>")
    if videos:
        out.append(f"<h2>Videos ({len(videos)})</h2><ul>")
        for v in videos:
            credit = v.get("video_credit") or v.get("channel_name") or ""
            out.append(f'<li><a href="{e(v.get("video_url", ""))}">{e(v.get("title", ""))}</a>'
                       f'{" <span class=meta>(" + e(credit) + ")</span>" if credit else ""}</li>')
        out.append("</ul>")
    out.append("</body></html>")
    return "\n".join(out)


@app.get("/admin/museums/{museum_id}/export")
def museum_export(museum_id: int):
    """A zip of one museum: museum.json, pages.json, faqs.json, videos.json,
    uploads/, index.html (readable) and README.txt."""
    import zipfile
    museum = next((m for m in _load_museums() if int(m.get("id") or 0) == museum_id), None)
    if museum is None:
        raise HTTPException(status_code=404, detail="Museum not found")
    mid = str(museum_id)
    pages = [p for p in _load_museum_pages() if str(p.get("museum_id") or "") == mid]
    faqs = []
    for rec in FAQ_ALL:
        if str(rec.get("museum_id") or "").strip() != mid:
            continue
        row = {k: rec[k] for k in _EXPORT_FAQ_FIELDS if k in rec}
        row["status"] = "accepted" if str(rec.get("chunk_id", "")).startswith(_ANSWERABLE_FAQ_PREFIXES) else "draft"
        faqs.append(row)
    faqs.sort(key=lambda r: (r["status"] != "accepted", str(r.get("display_order") or ""), r.get("chunk_id", "")))
    videos = [{k: v for k, v in rec.items() if k not in _EXPORT_VIDEO_DROP}
              for rec in _load_videos_raw() if str(rec.get("museum_id") or "").strip() == mid]

    # Every upload the museum's record, pages and entries refer to, and each
    # page's attachments, whether or not its content links to them.
    refs = set()
    blobs = [json.dumps(museum)] + [json.dumps(p) for p in pages] + [f.get("text", "") for f in faqs]
    for blob in blobs:
        for m in _UPLOAD_REF_RE.finditer(blob):
            refs.add((m.group(1), m.group(2)))
    missing = []
    slug = museum.get("slug") or f"museum-{museum_id}"
    stamp = _date.today().isoformat()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        dump = lambda obj: json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
        z.writestr("museum.json", dump(museum))
        z.writestr("pages.json", dump(pages))
        z.writestr("faqs.json", dump(faqs))
        z.writestr("videos.json", dump(videos))
        for kind, rel in sorted(refs):
            full = _export_upload_path(kind, rel)
            if full:
                z.write(full, f"uploads/{kind}/{rel}")
            else:
                missing.append(f"/{kind}/{rel}")
        z.writestr("index.html", _museum_export_html(museum, pages, faqs, videos))
        accepted = sum(1 for f in faqs if f["status"] == "accepted")
        z.writestr("README.txt", "\n".join([
            f"{museum.get('name') or 'Museum ' + mid}: export from submarinedocent.org, {stamp}",
            "",
            "index.html   everything below as one readable page",
            "museum.json  the museum's record: profile, patrols, highlights, visit links",
            f"pages.json   the museum's pages ({len(pages)})",
            f"faqs.json    questions and answers about the boat ({accepted} accepted, {len(faqs) - accepted} drafts)",
            f"videos.json  videos listed on the boat's page ({len(videos)}); the videos themselves stay with their owners",
            f"uploads/     photographs and documents the pages and entries use "
            f"({len(refs) - len(missing)} file{'' if len(refs) - len(missing) == 1 else 's'})",
            "",
            "Text: Creative Commons Attribution 4.0 International (CC BY 4.0), as for the rest of",
            "submarinedocent.org.",
            "",
            "Photographs and third-party video keep their own rights and are not covered by",
            "CC BY 4.0. Each is used with credit, and its credit is on the record beside it.",
            "",
            "Not included: who accepted each entry and review notes (internal working fields), and",
            "the rights notes kept on videos.",
        ] + (["", "Referenced but not found on the server:"] + missing if missing else [])) + "\n")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{slug}-export-{stamp}.zip"',
                             "Cache-Control": "no-store"})


# ── /recommendations: the handout card's address ─────────────────────────────
# The printed card's QR code and its printed text both give
# https://submarinedocent.org/recommendations (Irving, 1 January 2027).  The
# card will not be reprinted, so this address must keep working.  A 302, not a
# 301, so browsers do not cache the target and it can change later.  Answered in
# a middleware so /recommendations/, /Recommendations and any other
# capitalisation get the same single hop; a route would be case-sensitive and
# would send the trailing slash through an extra redirect first.
# RECOMMENDATIONS_CATEGORY must be the exact title of a category:
# _test/test_recommendations_url.py fails if the seed has no such category.
RECOMMENDATIONS_CATEGORY = "Recommendations"
RECOMMENDATIONS_TARGET = "/web/faqs.html?cat=" + urllib.parse.quote(RECOMMENDATIONS_CATEGORY)


@app.middleware("http")
async def recommendations_short_url(request: Request, call_next):
    if (request.method in ("GET", "HEAD")
            and request.url.path.rstrip("/").lower() == "/recommendations"):
        return RedirectResponse(url=RECOMMENDATIONS_TARGET, status_code=302)
    return await call_next(request)


# ── Museum short URLs ────────────────────────────────────────────────────────
# Registered LAST on purpose.  FastAPI matches routes in registration order, and
# a single-segment path parameter placed earlier would shadow /health, /ask,
# /faqs, /videos, /glossary and every other short route in this file.  Anything
# that is not a known museum slug falls through to a 404, which is what an
# unmatched single-segment path did before this existed.
@app.get("/{museum_slug}", include_in_schema=False)
def redirect_museum_slug(museum_slug: str, recording: Optional[str] = None):
    museum = _museum_by_slug(museum_slug)
    if museum is None:
        raise HTTPException(status_code=404, detail="Not found")
    # recording=1/0 is the screen-recording switch (web/recording-mode.js), so
    # /cod?recording=1 hides the banner as any other page does.  Only that
    # parameter is carried; nothing else in the query string reaches the page.
    suffix = f"&recording={recording}" if recording in ("0", "1") else ""
    return RedirectResponse(url=f"/web/museums.html?museum={museum.get('id')}{suffix}")
