"""Endpoints and static files for the Today page.

- POST /v1/web/login {"token"}: validate an API token and exchange it for an httpOnly cookie (session.py); POST /v1/web/logout signs out.
- POST /v1/web/activate {"code", "web"?}: reusable activation code → fresh watch2whoop://setup link (activation.py; page
  /app/activate.html#<code>). web=true (the page signing in on the web) mints only the login code, no OW invitation, so a
  link the app may still be opening keeps a valid OW code.
- POST /v1/web/ingest-token {"device"}: the Watch2Whoop app (in its WebView, with the page's cookie) gets an upload-only
  token for POST /v1/ingest/healthkit (rawdata/ingest.py); setup-link users have no account token of their own.
- GET /v1/web/me: current user + family members that can be switched to (shares), the "Ask the butler" (「问管家」) link, versions,
  feature flags on for this user and their A/B variants (rollout/), `upgrade` (R2 forced upgrade: state none / notice / block,
  client/policy.py), `me_links` when a plugin adds rows to the native Me page (me_links.py); also extends the cookie's lifetime.
- POST /v1/web/me-links/{key}/open: the address to open in the system browser for one of those rows (me_links.py).
- POST /v1/web/boot {"paths"}: the page's start-up GETs answered in one round trip (boot.py, flag boot_api).
- GET /v1/users/{user}/today, /sleep/nights, /trends, /days: aggregate endpoints (views.py), shares checked per block.
- /app/: PWA static files (static/, no build step); / redirects to /app/. The page itself (/app/, /app/index.html) links
  every script and stylesheet as name?v=<content fingerprint>; a request whose v matches the file's current fingerprint
  may be cached for a year (docs/ios-native-plan.md, section 3.1), everything else is revalidated every time.
- /app/media/: exercise demo images in the deployment's own media storage (BODY_MEDIA_DIR; training/media.py downloads them once).
"""
import hashlib
import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .. import auth, deps
from ..avatars import urls as avatar_urls
from ..training import catalog as tr_catalog
from . import activation, boot, login_codes, login_limit, me_links, session, views
from ..i18n import L
from ..records.defaults import with_label
from ..rollout import api as rollout_api, flags as rollout_flags
from ..appearance import store as appearance
from ..client import policy as upgrade_policy

STATIC = Path(__file__).parent / "static"
WEB_VERSION = "v2.160-2026-11-03"   # Today page frontend version (bump whenever the page changes)


router = APIRouter(tags=["web"])

# Inline style allowed: progress-bar widths use the style attribute; scripts only from this site.
# blob: for images / media: Jarvis reads a picked photo or video through an object URL to shrink it / take frames (ai-media.js)
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
       "manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


# Dependencies: fetch api.py's connection pool and current_user at request time (same as records/api.py, avoids circular imports)
def get_conn():
    from .. import api
    with api.pool.connection() as conn:
        yield conn


def current_user(request: Request, conn=Depends(get_conn)) -> dict:
    from .. import api
    return api.current_user(request, conn, request.headers.get("authorization"))


def owner(conn, viewer: dict, user: str) -> int:
    """Aggregates that check each block by its own scope (views.section): any share at all opens the request."""
    owner_id = deps.parse_user(viewer, user)
    if not views.has_any_share(conn, viewer["id"], owner_id):
        raise HTTPException(403, f"没有查看用户 {owner_id} 的授权")
    return owner_id


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=8, max_length=200)


def _me(user: dict) -> dict:
    out = {k: user.get(k) for k in ("id", "display_name", "role", "timezone", "token_scopes", "status", "language")}
    out["intro_seen"] = user.get("intro_seen_at") is not None   # first-run intro (issue #60, profile/api.py PUT /intro)
    return out


@router.post("/v1/web/login")
def login(body: LoginIn, request: Request, response: Response, conn=Depends(get_conn)):
    """Log into the web page with your own API token: on success set an httpOnly cookie that later requests rely on.
    Too many failures from one IP return 429 first (login_limit) without hitting the database."""
    ip = request.client.host if request.client else "?"
    wait = login_limit.retry_after(ip)
    if wait:
        raise HTTPException(429, "登录失败次数太多，请稍后再试", headers={"Retry-After": str(wait)})
    res = session.login(conn, body.token, request.headers.get("user-agent"))
    if res is None:
        login_limit.record_failure(ip)
        raise HTTPException(401, "token 无效或已吊销")
    login_limit.record_success(ip)
    session_id, user = res
    session.set_cookie(response, session_id, request)
    return _me(user)


class LoginCodeIn(BaseModel):
    code: str = Field(min_length=8, max_length=40)
    # app: the native iOS app (#340 N8) gets the device token, no cookie; watch: the Apple Watch redeems the code its phone
    # asked for (account/watch.py) and gets its own narrow token, no cookie
    client: str = Field("web", pattern="^(web|app|watch)$")


@router.post("/v1/web/login-code")
def login_with_code(body: LoginCodeIn, request: Request, response: Response, conn=Depends(get_conn)):
    """Log in with a one-time login code (from the Watch2Whoop app's setup info / QR code): issue a token specific to this
    device and set the same cookie. client=app: no cookie; the answer carries that token (Bearer for the native app).
    client=watch: only a watch code (POST /v1/account/watch-code) and only the watch token (scope watch + the phone's
    read / write, usable on the voice endpoints only); a sign-in code never works there, nor a watch code anywhere else."""
    if body.client == "watch":
        from ..account import watch as watch_tokens   # account imports web
        res = watch_tokens.redeem(conn, body.code)
        if res is None:
            raise HTTPException(401, "登录码无效、已用过或已过期")
        token, user = res
        return {**_me(user), "token": token}
    if body.client == "app":
        token = login_codes.redeem_token(conn, body.code)
        user = auth.user_for_token(conn, token) if token else None
        if user is None:
            raise HTTPException(401, "登录码无效、已用过或已过期")
        return {**_me(user), "token": token}
    res = login_codes.redeem(conn, body.code, request.headers.get("user-agent"))
    if res is None:
        raise HTTPException(401, "登录码无效、已用过或已过期")
    session_id, user = res
    session.set_cookie(response, session_id, request)
    return _me(user)


class ActivateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=40)
    web: bool = False   # activate.html signing in on the web: mint only a Today page login code (no OW invitation)


@router.post("/v1/web/activate")
def activate(body: ActivateIn, request: Request, conn=Depends(get_conn)):
    """Redeem a reusable activation code (activate.html#<code>) for a fresh watch2whoop://setup link (activation.py).
    No auth; failures are a generic 401 and count against the per-IP login failure limit (429 once exceeded)."""
    ip = request.client.host if request.client else "?"
    wait = login_limit.retry_after(ip)
    if wait:
        raise HTTPException(429, "失败次数太多，请稍后再试", headers={"Retry-After": str(wait)})
    res = activation.activate(conn, body.code, request.headers.get("user-agent"), str(request.base_url), mint_ow=not body.web)
    if res is None:
        login_limit.record_failure(ip)
        raise HTTPException(401, "激活码无效或已停用")
    return res


class IngestTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str = Field("iPhone", min_length=1, max_length=40)


@router.post("/v1/web/ingest-token")
def ingest_token(body: IngestTokenIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Upload-only token (scope ingest) for the app's raw data uploads. Cookie session with write permission only; a new
    token for the same device replaces the old one."""
    if viewer.get("auth") != "session":
        raise HTTPException(403, "只能在今天页登录后获取")
    if "write" not in (viewer.get("token_scopes") or []):
        raise HTTPException(403, "这个登录没有 write 权限")
    name = f"app:ingest:{body.device.strip()}"
    auth.revoke_tokens(conn, viewer["id"], name)
    token = auth.create_token(conn, viewer["id"], name, [auth.INGEST_SCOPE])
    conn.commit()
    return {"token": token, "scopes": [auth.INGEST_SCOPE]}


@router.post("/v1/web/logout", status_code=204)
def logout(request: Request, conn=Depends(get_conn)):
    session.logout(conn, request.cookies.get(session.COOKIE))
    response = Response(status_code=204)
    session.clear_cookie(response, request)
    return response


# ---- offline shell for the Watch2Whoop app (docs/offline-plan.md, section 5)
# The app's WKWebView has no service worker, so a cold start without network cannot open /app/. The app keeps this one
# file (index.html with every local stylesheet and script inlined) and opens it with loadHtmlString(baseUrl = the page's
# address): same origin, so the page reads the copies offline.js kept in IndexedDB. window.W2W_SHELL tells the page it
# runs from the copy: it sends nothing and asks the app to load the real page once the network is back. Public like the
# other static files; no user data in it. Local-first start (#337, apps after 1.0.9): the app also opens this copy first on a cold
# start, with the marker renamed to window.W2W_LOCAL: then it is the ordinary page (it sends requests, draws the last data
# from IndexedDB first, cached_first_paint) and only saves the round trip for the HTML.
_SCRIPT = re.compile(r'<script src="([\w.-]+\.js)"( defer)?></script>')
_STYLE = re.compile(r'<link rel="stylesheet" href="([\w.-]+\.css)">')
_LAZY = re.compile(r'<script type="w2w/lazy"(?: data-lang="\w+")? src="([\w.-]+\.js)"></script>')   # not loaded until needed (index.html)
_GATE = re.compile(r'<script data-w2w="gate" src="[\w.-]+\.js"></script>\n?')                    # lang-gate.js: loads i18n-en.js only for English
_shell_cache: dict[str, str] = {}


def offline_shell_html() -> str:
    if WEB_VERSION not in _shell_cache:
        def read(m: re.Match, tag: str) -> str:   # a closing tag inside the text would end the element early
            return (STATIC / m.group(1)).read_text(encoding="utf-8").replace(f"</{tag}", f"<\\/{tag}")
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = _GATE.sub("", html)                 # the copy carries the English table itself: no gate that loads it later
        html = _LAZY.sub(r'<script src="\1" defer></script>', html)   # on-demand scripts are ordinary inline scripts here
        html = _SCRIPT.sub(lambda m: f"<script>{read(m, 'script')}\n</script>", html)
        html = _STYLE.sub(lambda m: f"<style>{read(m, 'style')}</style>", html)
        marker = f'<script>window.W2W_SHELL = {json.dumps(WEB_VERSION)};</script>\n'
        _shell_cache.clear()
        _shell_cache[WEB_VERSION] = html.replace("</head>", marker + "</head>", 1)
    return _shell_cache[WEB_VERSION]


@router.get("/app/offline-shell.html", include_in_schema=False)
def offline_shell(request: Request):
    # The app (versions after 1.0.9) asks once per run with If-None-Match: 304 while its copy is current, so a cold start that opens the
    # copy first (local-first start, #337) costs one small request instead of the whole page.
    html = offline_shell_html()
    etag = '"' + hashlib.sha256(html.encode()).hexdigest()[:20] + '"'
    headers = {"X-Web-Version": WEB_VERSION, "ETag": etag, "Cache-Control": "no-cache"}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return Response(html, media_type="text/html; charset=utf-8", headers=headers)


# ---- fingerprinted static files (docs/ios-native-plan.md, section 3.1)
# The page is revalidated every time (ETag, 304 when unchanged); the files it links carry ?v=<fingerprint of the content>.
# Only a request whose v is the file's current fingerprint gets a year of caching, so an older page asking for a file that
# changed since gets the new content without the long cache, never the reverse. The offline shell and the service worker
# read the files by their plain names and are not affected.
_ASSET = re.compile(r'(<script src="|<script type="w2w/lazy"(?: data-lang="\w+")? src="|<script data-w2w="gate" src="|<link rel="stylesheet" href=")([\w.-]+\.(?:js|css))(")')
_fingerprints: dict[str, tuple[int, str]] = {}   # file name -> (mtime_ns, fingerprint)
IMMUTABLE = "public, max-age=31536000, immutable"


def fingerprint(name: str) -> str | None:
    """First 12 hex digits of the sha256 of a top-level static file; None for anything else."""
    if "/" in name or name.startswith("."):
        return None
    try:
        mtime = (STATIC / name).stat().st_mtime_ns
    except OSError:
        return None
    hit = _fingerprints.get(name)
    if hit is None or hit[0] != mtime:
        hit = _fingerprints[name] = (mtime, hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:12])
    return hit[1]


def page_html() -> str:
    def versioned(m: re.Match) -> str:
        v = fingerprint(m.group(2))
        return f"{m.group(1)}{m.group(2)}?v={v}{m.group(3)}" if v else m.group(0)
    return _ASSET.sub(versioned, (STATIC / "index.html").read_text(encoding="utf-8"))


@router.api_route("/app/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/app/index.html", methods=["GET", "HEAD"], include_in_schema=False)
def page(request: Request):
    html = page_html()
    etag = '"' + hashlib.sha256(html.encode()).hexdigest()[:20] + '"'
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers={"ETag": etag})
    return Response(html, media_type="text/html; charset=utf-8", headers={"ETag": etag})


@router.get("/v1/web/me")
def web_me(request: Request, response: Response, conn=Depends(get_conn), viewer=Depends(current_user)):
    if viewer.get("auth") == "session":  # Renew: recompute the cookie Max-Age from now
        session.set_cookie(response, request.cookies[session.COOKIE], request)
    from .. import api
    from ..ai.api import ai_status  # AI integration layer: which AI Jarvis uses (ai/choice.py); the butler link only when that is the pick
    ai = ai_status(conn, viewer)
    me = _me(viewer)
    me["avatar"] = avatar_urls.urls_for(conn, viewer["id"], [viewer["id"]]).get(viewer["id"])   # my own picture (#200)
    look = {"appearance": appearance.get(conn, viewer["id"])} if rollout_flags.enabled(conn, viewer["id"], appearance.FEATURE) else {}   # theme + quote (#126)
    if rollout_flags.enabled(conn, viewer["id"], "native_sync"):   # the native app pulls when this differs from its own (#340 N2)
        from ..nativesync import store as sync_store
        look["data_version"] = sync_store.data_version(conn, viewer["id"])
    links = me_links.for_me(conn, viewer)
    if links:   # rows a plugin adds to the native Me page; no key at all otherwise
        look["me_links"] = links
    from ..ai import capabilities as jarvis_caps
    cap_summary = jarvis_caps.me_summary(conn, viewer["id"], upgrade_policy.client_of(request, viewer),
                                         request.headers.get("x-app-capabilities"))
    if cap_summary is not None:
        look["jarvis_capabilities"] = cap_summary
    return {"me": me, "viewable": views.viewable(conn, viewer),
            "audience": views.audience(conn, viewer),   # who can see my data (UI 2.0.1 Me share face); mine only
            "assistant_url": ai.get("assistant_url"), "ai": ai,
            "today": views.local_today(conn, viewer["id"]),
            **rollout_api.for_user(conn, viewer["id"]),   # feature flags on for me, my A/B variants (rollout/)
            **look,
            "upgrade": upgrade_policy.for_request(conn, request, viewer),   # R2: none / notice / block (client/policy.py)
            "version": {"web": WEB_VERSION, "api": api.app.version}}


@router.get("/v1/users/{user}/audience")
def my_audience(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Everyone who can see my data right now and what (the full list behind /v1/web/me `audience`). Own only."""
    deps.require_self(viewer, user, L("只能看自己的", "Your own only"))
    return views.audience(conn, viewer, limit=None)


@router.post("/v1/web/me-links/{key}/open")
def open_me_link(key: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The address to open in the system browser for a row of `me_links` (with a one-time login code in its fragment when the row asks for one)."""
    url = me_links.open_url(conn, viewer, key)
    if url is None:
        raise HTTPException(404, "Not Found")
    return {"url": url}


@router.get("/v1/users/{user}/today")
def today(user: str, day: Annotated[date | None, Query(alias="date")] = None,
          conn=Depends(get_conn), viewer=Depends(current_user)):
    """Everything the Today page needs in one call: scores (recovery, sleep, yesterday's strain, CTL/ATL/TSB interpretation, empty scores carry a reason), today's reminders,
    today's planned training (banned / caution exercises, load suggestions), today's nutrition vs targets. Each block is authorised separately by shares."""
    return views.today(conn, viewer, owner(conn, viewer, user), day)


@router.get("/v1/users/{user}/training/week")
def training_week(user: str, day: Annotated[date | None, Query(alias="date")] = None,
                  conn=Depends(get_conn), viewer=Depends(current_user)):
    """Record tab, training page: this week's plan (Monday–Sunday), load suggestions of the last 7 days, caution / banned exercises in the plan (scope training)."""
    owner_id = owner(conn, viewer, user)
    d = day or views.local_today(conn, owner_id)
    return views.section(conn, viewer["id"], owner_id, "training", lambda: views.training_week(conn, viewer["id"], owner_id, d))


@router.get("/v1/users/{user}/journal/frequent")
def journal_frequent(user: str, end: date | None = None, days: Annotated[int, Query(ge=7, le=365)] = 30,
                     limit: Annotated[int, Query(ge=1, le=30)] = 8, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The "frequent" row on the log page: journal items logged most in the last `days` days (up to `limit`), padded in default order to at least 6 (scope journal)."""
    owner_id = owner(conn, viewer, user)
    if not views.auth.can_view(conn, viewer["id"], owner_id, "journal"):
        raise HTTPException(403, f"没有查看用户 {owner_id} 的 journal 的授权")
    return with_label(views.frequent_journal(conn, owner_id, end, days, limit, min(6, limit)))


@router.get("/v1/users/{user}/sleep/nights")
def sleep_nights(user: str, end: date | None = None, days: Annotated[int, Query(ge=1, le=60)] = 14,
                 conn=Depends(get_conn), viewer=Depends(current_user)):
    """Last N nights (by wake-up date): main sleep's bedtime / wake time (user timezone), minutes per stage, naps, sleep score and sleep need."""
    owner_id = owner(conn, viewer, user)
    if not views.auth.can_view(conn, viewer["id"], owner_id, "sleep"):
        raise HTTPException(403, f"没有查看用户 {owner_id} 的 sleep 的授权")
    return views.sleep_nights(conn, viewer, owner_id, end, days)


@router.get("/v1/users/{user}/trends")
def trends(user: str, end: date | None = None, days: Annotated[int, Query(ge=7, le=365)] = 90,
           conn=Depends(get_conn), viewer=Depends(current_user)):
    """Trends tab: every WHOOP metric as a daily series ending on `end` (recovery, HRV, resting HR, respiration, SpO2, wrist temperature,
    sleep need / debt / performance, restorative sleep, strain + target band, CTL / ATL / TSB, aerobic minutes, steps, energy, stress,
    resilience, VO2max, weight, body age …) with a 7-day rolling mean and the previous period's mean, plus status cards as of `end`
    (HRV status, training status, load focus, resilience, chronotype, illness risk, body battery, recovery time). See trends/series.py."""
    return views.trends(conn, viewer, owner(conn, viewer, user), end, days)


@router.get("/v1/users/{user}/days")
def month_days(user: str, month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
         conn=Depends(get_conn), viewer=Depends(current_user)):
    """Today page look-back calendar: for each day of `month` (YYYY-MM, default this month) whether scores / sleep / training / daily metrics exist, the recovery score and colour,
    and the earliest day with data (first). Each category is authorised by shares, same auth as /today."""
    owner_id = owner(conn, viewer, user)
    return views.month_days(conn, viewer, owner_id, month or views.local_today(conn, owner_id).strftime("%Y-%m"))


class MediaFiles(StaticFiles):
    """Exercise demo images (BODY_MEDIA_DIR/…): the directory is looked up per request, so it may appear after start-up."""

    def __init__(self):
        super().__init__(directory=tr_catalog.media_dir(), check_dir=False)

    async def check_config(self) -> None:   # no media downloaded yet = every image is a 404, not a server error
        return None

    def lookup_path(self, path: str):
        self.all_directories = [str(tr_catalog.media_dir())]
        return super().lookup_path(path)


async def security_headers(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/app/media/"):   # exercise demo images: pinned upstream commit, never change
        response.headers["Cache-Control"] = "public, max-age=2592000, immutable"
    elif path.startswith("/app"):
        response.headers["Content-Security-Policy"] = CSP
        v = request.query_params.get("v")
        if v and response.status_code in (200, 304) and v == fingerprint(path.removeprefix("/app/")):
            response.headers["Cache-Control"] = IMMUTABLE   # this exact content, linked by the page as name?v=<fingerprint>
        else:
            response.headers["Cache-Control"] = "no-cache"  # Revalidate with the server every time (offline is covered by the service worker)
    if path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "private, no-store")
        # Time spent in the app (until the headers; a streamed answer goes on after it): lets nginx logs and the page see
        # server time apart from the network (docs/ios-native-plan.md, section 1.2). A duration only, no user data.
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def install(app: FastAPI) -> None:
    """Call once from api.py: endpoints, static files, security headers."""
    app.include_router(router)
    app.include_router(boot.router)   # POST /v1/web/boot: start-up reads in one round trip (boot.py, flag boot_api)
    # Exercise demo images downloaded once by `body-engine fetch-exercise-db --images` (training/media.py); mounted before /app
    app.mount("/app/media", MediaFiles(), name="media")
    app.mount("/app", StaticFiles(directory=STATIC, html=True), name="web")
    app.add_api_route("/", lambda: RedirectResponse("/app/"), include_in_schema=False)
    app.middleware("http")(security_headers)
