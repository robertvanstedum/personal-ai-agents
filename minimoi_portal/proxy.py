"""
minimoi_portal/proxy.py — Reverse proxy for Curator and Mein Deutsch backends.

Forwards authenticated requests to the backend Flask apps and rewrites
HTML content so all internal links resolve correctly through the portal prefix.

Rewriting strategy:
  - HTML: tag attributes (href/src/action/data-src/data-url) + inline style url()
          + inline <script> blocks + injected portal nav bar
  - CSS:  url('/...') references
  - JS:   external .js files — fetch/axios/url patterns rewritten
  - Template literals (fetch(`/...`)) are NOT rewritten — known gap for
    dynamically-constructed paths. Good enough for portfolio use.
"""

import json
import posixpath
import re
from urllib.parse import unquote

import requests
from bs4 import BeautifulSoup
from flask import Response, request

from minimoi_portal.workspaces import workspace_navigation

# Headers that must not be forwarded between proxies
_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    "content-encoding", "content-length",
})

# JS content types
_JS_TYPES = ("application/javascript", "text/javascript", "application/x-javascript")



def _already_prefixed(path: str, prefix: str) -> bool:
    """True when an absolute path already carries the portal prefix.

    Backends that know their own base path (IoT Connect with
    IOTCONNECT_ROOT_PATH set) emit URLs that are already correct; rewriting
    them again would produce /app/x/app/x/... . Every rewrite site below is
    therefore idempotent.
    """
    if not prefix:
        return True
    return path == prefix or path.startswith(prefix + "/")


def _prefix_match(m: "re.Match", prefix: str) -> str:
    """Regex replacement: prefix group(2) unless the text at that point is
    already prefixed (idempotent form of `group(1) + prefix + group(2)`)."""
    s, i = m.string, m.start(2)
    if s.startswith(prefix, i):
        j = i + len(prefix)
        if j == len(s) or s[j] in "/'\"`?#) ;,":
            return m.group(0)
    return m.group(1) + prefix + m.group(2)

def _rewrite_js(text: str, portal_prefix: str) -> str:
    """Rewrite absolute URL paths inside a JavaScript string."""
    # fetch('/...') and fetch("/...")
    text = re.sub(
        r"""(fetch\s*\(\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # fetch(`/...`) — template literals e.g. fetch(`/api/foo?x=${bar}`)
    # Rewrites the leading path prefix before any ${ expression or ?
    text = re.sub(
        r"""(fetch\s*\(\s*`)(/[^`?#$])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # postJSON('/...') — common helper wrapper around fetch used in German app
    text = re.sub(
        r"""(postJSON\s*\(\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # axios.get('/...'), axios.post('/...'), etc.
    text = re.sub(
        r"""(axios\.\w+\s*\(\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # url: '/...' patterns in JS objects/options
    text = re.sub(
        r"""(url\s*:\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # XMLHttpRequest .open("GET", '/...')
    text = re.sub(
        r"""(\.open\s*\(\s*['"][A-Z]+['"]\s*,\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    # window.location assignments: window.location = '/...'
    text = re.sub(
        r"""(window\.location(?:\.href)?\s*=\s*['"])(/[^'"?#`])""",
        lambda m: _prefix_match(m, portal_prefix),
        text,
    )
    return text


def _portal_nav_html(user: dict, portal_prefix: str) -> str:
    """
    Render a slim fixed portal nav bar to inject at the top of every proxied page.
    Self-contained inline CSS + per-backend offset rules so it works regardless of
    the backend's own styles.

    Strategy: position:fixed (not sticky) so the nav bar is removed from normal flow
    and doesn't disrupt the Curator's display:flex body layout.
    Companion <style> block offsets each backend's own sticky elements by 38px.
    """
    display_name = user.get("display_name", user.get("username", "")) if user else ""

    # The dashboard's palette (Review 06): deep green strip, italic orange brand, light workspace links; the active
    # one white with a 2 px orange underline. Guild pages (inline styles blocked by their CSP) take the same look from
    # the --gu-portal-* tokens and the is-active class.
    prefixes = {
        "curator": "/app/curator",
        "german": "/app/german",
        "portuguese": "/app/portuguese",
        "guild": "/guild",
        "cos": "/app/cos",
    }
    nav_links = []
    for workspace in workspace_navigation(user):
        label = workspace.get("short_label", workspace["label"])
        active = prefixes.get(workspace["key"]) == portal_prefix
        nav_links.append(
            # Guild opens his chat where this host has one (app.guild_open); its welcome page stays behind the Guild mark (Robert, 7 Nov 2026).
            f'<a href="{"/guild/open" if workspace["key"] == "guild" else workspace["path"]}" '
            f'class="portal-workspace-link{" is-active" if active else ""}" '
            f'style="color:{"#ffffff" if active else "rgba(247,240,228,.8)"};text-decoration:none;'
            f'display:inline-flex;align-items:center;height:100%;padding-top:2px;'
            f'border-bottom:2px solid {"#c76736" if active else "transparent"};'
            f'{"font-weight:600;" if active else ""}">{label}</a>'
        )
    workspace_links = "".join(nav_links)

    # Per-backend layout offset so backend sticky elements don't hide under our nav.
    # Curator body is display:flex (row) — padding-top pushes the flex row down.
    # German/Portuguese body is block — padding-top pushes block content down.
    if portal_prefix == "/app/curator":
        offset_css = (
            "body{padding-top:38px!important;}"
            "nav.curator-subnav{top:38px!important;max-width:100%;overflow-x:auto;"
            "overflow-y:hidden;scrollbar-width:none;}"
            "nav.curator-subnav::-webkit-scrollbar{display:none;}"
            "nav.curator-subnav .subnav-tab{flex:0 0 auto;}"
        )
    elif portal_prefix in ("/app/german", "/app/portuguese"):
        offset_css = (
            "body{padding-top:38px!important;}"
            "@media (min-width:769px){nav{top:38px!important;}}"
        )
    else:
        offset_css = "body{padding-top:38px!important;}"

    return f"""
<style id="portal-offset-css">
  {offset_css}
  #portal-nav-bar, #portal-nav-bar * {{ box-sizing:border-box; }}
  #portal-nav-workspaces {{
    min-width:0;display:flex;align-items:center;gap:14px;
    white-space:nowrap;align-self:stretch;
  }}
  @media (max-width:768px) {{
    #portal-nav-bar {{ padding:0 10px!important; }}
    #portal-nav-brand {{
      flex:0 0 auto;margin-right:10px!important;white-space:nowrap;
    }}
    #portal-nav-divider {{ display:none; }}
    #portal-nav-workspaces {{
      flex:1 1 auto;overflow-x:auto;overflow-y:hidden;
      gap:16px;padding:0 4px;
      scrollbar-width:none;-webkit-overflow-scrolling:touch;
      overscroll-behavior-x:contain;
    }}
    #portal-nav-workspaces::-webkit-scrollbar {{ display:none; }}
    .portal-workspace-link {{
      flex:0 0 auto;margin-right:0!important;white-space:nowrap;
    }}
    .portal-nav-account, .portal-nav-signout {{ display:none; }}
  }}
</style>
<div id="portal-nav-bar" style="
  position:fixed;top:0;left:0;right:0;z-index:999999;
  height:38px;background:#0b2c24;color:rgba(247,240,228,.8);
  display:flex;align-items:center;padding:0 16px;gap:0;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
  font-size:13px;border-bottom:1px solid rgba(255,255,255,0.08);
  box-shadow:0 1px 8px rgba(0,0,0,0.4);
">
  <a id="portal-nav-brand" href="/dashboard" style="color:#c76736;font-family:'Playfair Display',Georgia,serif;font-style:italic;font-weight:600;font-size:17px;line-height:1;text-decoration:none;margin-right:16px;">mini-moi</a>
  <span id="portal-nav-divider" style="color:rgba(247,240,228,0.25);margin-right:16px;">|</span>
  <span id="portal-nav-workspaces">{workspace_links}</span>
  <a class="portal-nav-account" href="/account/password" style="color:rgba(247,240,228,0.55);text-decoration:none;margin-left:auto;margin-right:12px;">{display_name}</a>
  <a class="portal-nav-signout" href="/logout" style="color:rgba(247,240,228,0.7);text-decoration:none;font-size:12px;">Sign out</a>
</div>
"""


# Headers that stop at the portal: Host, and the portal's own write-guard token.
_PORTAL_ONLY = {"host", "x-csrf-token"}


def _forward_headers(user: dict | None, strip_header_prefixes: tuple[str, ...] = ()) -> dict:
    """The headers a backend receives: the client's, minus hop-by-hop, Host and
    the portal's write-guard token,
    minus EVERY client-supplied X-Minimoi-* header, plus the portal's own
    identity headers for the signed-in user.

    SECURITY: only portal-derived X-Minimoi-* values may ever reach a backend.
    Without the strip, a request lacking a session auth_id could smuggle a
    spoofed X-Minimoi-Auth-Id straight through to the domain apps.
    strip_header_prefixes: extra client header prefixes (lower-case) that must
    never reach this backend (for example ("x-demo-",) for IoT Connect).
    """
    headers = {
        k: v for k, v in request.headers
        if k.lower() not in _HOP_BY_HOP
        and k.lower() not in _PORTAL_ONLY
        and not k.lower().startswith("x-minimoi-")
        and not k.lower().startswith("x-portal-")         # portal-signed assertions are only ever the portal's own (F3)
        and not any(k.lower().startswith(p) for p in strip_header_prefixes)
    }
    if user:
        headers["X-Minimoi-User-Tier"] = user.get("tier", "guest")
        if user.get("display_name"):
            headers["X-Minimoi-Display-Name"] = user["display_name"]
        if user.get("auth_id"):
            headers["X-Minimoi-Auth-Id"] = str(user["auth_id"])
        if user.get("username"):
            headers["X-Minimoi-Username"] = user["username"]
    return headers


def _internal_domain_api_path(path: str) -> bool:
    # Do not expose the internal signed API via an authenticated browser proxy.
    # Account for URL decoding and dot-segment normalization on either hop.
    decoded = path
    for _ in range(4):
        expanded = unquote(decoded)
        if expanded == decoded:
            break
        decoded = expanded
    else:
        return True  # refuse excessive nested encodings rather than guess
    # Werkzeug has already decoded the route once. URL delimiters must never
    # reach requests' URL parser after our namespace check (including nested
    # encodings); otherwise ?/# can hide the path that reaches the backend.
    if any(c in decoded for c in ('?', '#', '%', '\\', ';')) or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        return True
    # Refuse ambiguous path segments before either HTTP library normalizes them.
    # RFC3986 and posixpath disagree when '..' follows an empty segment.
    if '//' in decoded or any(part in {'.', '..'} for part in decoded.split('/')):
        return True
    normalized = posixpath.normpath('/' + decoded.lstrip('/'))
    return normalized == '/internal' or normalized.startswith('/internal/')


def proxy_to(backend_url: str, path: str, portal_prefix: str,
             user: dict | None = None,
             strip_header_prefixes: tuple[str, ...] = (),
             forward_prefix: bool = False,
             head_meta: dict[str, str] | None = None,
             verified_cos_voice_write: bool = False,
             head_tags: list[tuple[str, dict[str, str]]] | None = None) -> Response:
    """
    Forward the current Flask request to backend_url/path.
    Rewrites URLs in HTML, CSS, and JS responses so they resolve
    correctly through the portal prefix.

    portal_prefix: e.g. '/app/curator' or '/app/german'
    backend_url:   e.g. 'http://localhost:8766'
    path:          the remaining path after stripping the portal prefix
    user:          current logged-in user dict (for nav bar injection)
    strip_header_prefixes: extra client header prefixes (lower-case) that must
                   never reach this backend — e.g. ("x-demo-",) for IoT Connect,
                   whose local persona headers are not a hosted identity.
    forward_prefix: send the backend the FULL path including portal_prefix.
                   Required for backends configured with a root path (IoT Connect
                   with IOTCONNECT_ROOT_PATH): Starlette matches routes on either
                   form but serves mounted static files only under the prefix.
    head_meta:     <meta name=… content=…> tags the portal adds to an HTML
                   page's <head> (for example the page's write-guard token).
    head_tags:     other (tag, attributes) the portal adds to an HTML page's <head> after the URL rewrite, so their
                   site-root URLs stay as given (the phone push manifest and icons, #787). A backend tag of the same
                   name or rel is dropped first.
    """
    if _internal_domain_api_path(path):
        return Response(status=404)
    if forward_prefix:
        target = f"{backend_url}{portal_prefix}/{path.lstrip('/')}"
    else:
        target = f"{backend_url}/{path.lstrip('/')}"
    if request.query_string:
        target += f"?{request.query_string.decode()}"

    # Forward request headers minus hop-by-hop; identity is the portal's own.
    fwd_headers = _forward_headers(user, strip_header_prefixes)
    body = request.get_data()
    if portal_prefix == "/app/cos" and user:
        from minimoi_portal import assurance_signin
        worker_chat = assurance_signin.is_worker(user) and assurance_signin.cos_chat_allowed(path, request.method)
        owner_write = (verified_cos_voice_write is True and request.method not in ("GET", "HEAD", "OPTIONS")
                       and assurance_signin.cos_write_may_be_signed(user, path, request.method))
        if worker_chat or owner_write:
            assertion = _cos_owner_assertion(user, "/" + path.lstrip("/"), body)
            if assertion:                       # without a key nothing is added and CoS refuses the write (fails closed)
                fwd_headers[_COS_OWNER_HEADER] = assertion

    try:
        resp = requests.request(
            method=request.method,
            url=target,
            headers=fwd_headers,
            data=body,
            allow_redirects=False,
            timeout=_route_timeout(portal_prefix, path, request.method),
        )
    except requests.exceptions.ConnectionError:
        return Response(
            "<h2>Backend unavailable</h2><p>The app is not running. Try again shortly.</p>",
            status=503,
            content_type="text/html",
        )
    except requests.exceptions.ReadTimeout:
        return _timed_out(portal_prefix, path)
    except requests.exceptions.RequestException:
        return _backend_error()

    # Rewrite Location header on redirects
    if resp.status_code in (301, 302, 303, 307, 308):
        location = resp.headers.get("Location", "")
        if location.startswith("/") and not location.startswith("//") \
                and not _already_prefixed(location, portal_prefix):
            location = f"{portal_prefix}{location}"
        return Response(status=resp.status_code, headers={"Location": location})

    # Filter hop-by-hop response headers
    resp_headers = {
        k: v for k, v in resp.headers.items()
        if k.lower() not in _HOP_BY_HOP
    }

    content_type = resp.headers.get("content-type", "")

    # ── HTML: rewrite internal URLs ───────────────────────────────────────
    if "text/html" in content_type:
        soup = BeautifulSoup(resp.content, "html.parser")

        # Rewrite tag attributes (href, src, action, data-* URL attrs)
        for tag in soup.find_all(True):
            for attr in ("href", "src", "action", "data-src", "data-url"):
                val = tag.get(attr, "")
                # Explicit cross-domain navigation belongs to the portal, not
                # the proxied backend. Keep backend assets/API URLs prefixed.
                if (attr == "href" and tag.name == "a" and tag.has_attr("data-portal-link")
                        and (val == "/guild-next" or val.startswith("/guild-next/"))):
                    continue
                if (val and val.startswith("/") and not val.startswith("//")
                        and not _already_prefixed(val, portal_prefix)):
                    tag[attr] = f"{portal_prefix}{val}"

            # Rewrite inline style background-image: url('/...')
            style_val = tag.get("style", "")
            if style_val and "url(" in style_val:
                new_style = re.sub(
                    r"""(url\s*\(\s*['"]?)(/[^'")?#])""",
                    lambda m: _prefix_match(m, portal_prefix),
                    style_val,
                )
                if new_style != style_val:
                    tag["style"] = new_style

        # Rewrite absolute asset URLs declared inside inline <style> blocks.
        # Attribute-level rewriting above cannot see CSS rules such as
        # body::before { background: url('/static/...') }.
        for style in soup.find_all("style"):
            if not style.string or "url(" not in style.string:
                continue
            style.string = re.sub(
                r"""(url\s*\(\s*['"]?)(/[^/'")?#])""",
                lambda m: _prefix_match(m, portal_prefix),
                style.string,
            )

        # Rewrite inline <script> blocks
        for script in soup.find_all("script"):
            if script.string:
                script.string = _rewrite_js(script.string, portal_prefix)

        # Portal-supplied <meta> tags (for example the page's write-guard token).
        if head_meta:
            head = soup.find("head")
            if head is None:
                head = soup.new_tag("head")
                (soup.html or soup).insert(0, head)
            for name, content in head_meta.items():
                for old in head.find_all("meta", attrs={"name": name}):
                    old.decompose()                  # the backend can never supply its own
                head.append(soup.new_tag("meta", attrs={"name": name, "content": content}))
        if head_tags:
            head = soup.find("head")
            if head is None:
                head = soup.new_tag("head")
                (soup.html or soup).insert(0, head)
            for tag, attrs in head_tags:
                same = {k: attrs[k] for k in ("name", "rel") if k in attrs}
                for old in head.find_all(tag, attrs=same):
                    old.decompose()
                head.append(soup.new_tag(tag, attrs=dict(attrs)))

        # Inject portal nav bar + any guest-specific overrides right after <body>
        body = soup.find("body")
        if body:
            nav_html = _portal_nav_html(user, portal_prefix)
            # For guest users on German: hide owner-only nav links
            if user and user.get("tier") == "guest" and portal_prefix == "/app/german":
                nav_html += """
<style>
  a[href="/app/german/admin"] { display: none !important; }
</style>"""
            nav_soup = BeautifulSoup(nav_html, "html.parser")
            body.insert(0, nav_soup)

        # ── Inject per-app offset CSS so sticky elements clear the portal nav ─
        if portal_prefix == "/app/curator":
            offset_css = (
                "body{padding-top:38px!important;}"
                "nav.curator-subnav{top:38px!important;max-width:100%;overflow-x:auto;"
                "overflow-y:hidden;scrollbar-width:none;}"
                "nav.curator-subnav::-webkit-scrollbar{display:none;}"
                "nav.curator-subnav .subnav-tab{flex:0 0 auto;}"
            )
            style_tag = soup.new_tag("style")
            style_tag.string = offset_css
            head = soup.find("head")
            if head:
                head.append(style_tag)

        resp_headers.pop("Content-Type", None)
        return Response(
            str(soup).encode("utf-8"),
            status=resp.status_code,
            headers=resp_headers,
            content_type="text/html; charset=utf-8",
        )

    # ── CSS: rewrite url('/...') references ──────────────────────────────
    if "text/css" in content_type:
        text = resp.text
        text = re.sub(
            r"""(url\s*\(\s*['"]?)(/[^'")?#])""",
            lambda m: _prefix_match(m, portal_prefix),
            text,
        )
        resp_headers.pop("Content-Type", None)
        return Response(
            text.encode("utf-8"),
            status=resp.status_code,
            headers=resp_headers,
            content_type="text/css; charset=utf-8",
        )

    # ── JavaScript: rewrite absolute paths in external .js files ─────────
    if any(jt in content_type for jt in _JS_TYPES):
        text = _rewrite_js(resp.text, portal_prefix)
        resp_headers.pop("Content-Type", None)
        return Response(
            text.encode("utf-8"),
            status=resp.status_code,
            headers=resp_headers,
            content_type="application/javascript; charset=utf-8",
        )

    # ── Static assets (images, fonts, etc.): pass through with cache headers ─
    # Add a 1-hour browser cache for images/fonts so they only proxy once.
    if any(t in content_type for t in ("image/", "font/", "application/font")):
        resp_headers.setdefault("Cache-Control", "public, max-age=3600")
        resp_headers.setdefault("Vary", "Accept-Encoding")
    elif "text/html" in content_type:
        resp_headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        resp_headers["Pragma"] = "no-cache"

    # ── Everything else: pass through as-is ──────────────────────────────
    return Response(
        resp.content,
        status=resp.status_code,
        headers=resp_headers,
        content_type=content_type,
    )


# ── Timeouts per route (#262) ─────────────────────────────────────────────────
# The generic bound is 30 s (connect 5 s). A backend route with a longer bound
# of its own gets a portal bound just past it, so the backend's own answer (or
# its own timeout) always arrives first: CoS's turns wait up to 120 s for Agent
# A (domains/cos/backends/openclaw_backend.py, _TURN_TIMEOUT_SECONDS).
DEFAULT_TIMEOUT = (5, 30)
ROUTE_TIMEOUTS = {
    ("/app/cos", "POST", "ui/send"): (5, 125),
    ("/app/cos", "POST", "chat"): (5, 125),
    # Chief of Staff's direct voice (Spec 165 v0.3 §6.7): a consult's request is answered by 25 s (pending after that: the
    # core's CONSULT_WAIT_S), so this bound holds. Her turn itself runs on in its worker for typed Confer's own bound plus
    # slack (domains/cos/direct_voice.py turn_deadline(): 120 s + 10 s, A2-D1); its result is said when it lands, or kept
    # as a late receipt after End.
    ("/app/cos", "POST", "api/realtime-voice/direct/api/realtime-voice/consult"): (5, 40),
}
# Routes whose path names a session: her summary waits for its one bounded gateway call, or joins one running (§6.7).
ROUTE_TIMEOUT_PATTERNS = (
    (("/app/cos", "POST"), re.compile(r"api/realtime-voice/direct/api/realtime-voice/session/[0-9a-f-]{36}/summary"), (5, 60)),
)
# The POSTs the portal marks verified for cos-scheduler once its owner and CSRF gates have passed (app.cos_proxy).
_COS_VOICE_WRITES = ("api/realtime-voice/managed/", "api/realtime-voice/direct/")
# In flight's writes (Review 06) get the same marker, after the same owner and CSRF gates: the CoS app's table writes to
# the CoS store in Robert's name. They carry the same signed owner assertion (F3), never a bare marker header.
_COS_OWNER_WRITES = ("ui/api/in-flight/",)
# F3 (partnership v1.1 B0-2): those writes carry a portal-signed assertion bound to the exact request, not a header CoS
# would have to trust. Key: PORTAL_COS_OWNER_KEY_FILE (one line <kid>:<secret>, shared only with cos-scheduler);
# environment name: PORTAL_COS_OWNER_ENV. Either missing: no assertion, and CoS refuses the write.
_COS_OWNER_HEADER = "X-Portal-Owner-Assertion"


def _cos_owner_assertion(user, backend_path, body):
    import os
    from core import portal_assertion as PA
    key = PA.load_key(os.environ.get("PORTAL_COS_OWNER_KEY_FILE"))
    env = os.environ.get("PORTAL_COS_OWNER_ENV")
    owner = user.get("auth_id") or user.get("username")
    if key is None or not env or not owner:
        import logging
        logging.getLogger(__name__).warning("CoS owner write sent unsigned: PORTAL_COS_OWNER_KEY_FILE/ENV not usable; "
                                            "CoS will refuse it")
        return None
    from minimoi_portal import assurance_signin
    if assurance_signin.is_worker(user):
        subject = "assurance:" + str(owner)
        marked = True
    else:
        subject = f"owner:{owner}"
        marked = assurance_signin.marks_test_chat(user)
    return PA.sign(key, audience="cos-owner", subject=subject, method=request.method,
                   target=PA.canonical_target(backend_path, request.query_string), body=body, env=env,
                   uat=marked)  # staging UAT keeps the owner subject; the production worker does not


def _route_timeout(portal_prefix: str, path: str, method: str):
    key = (portal_prefix, method.upper(), (path or "").strip("/"))
    if key in ROUTE_TIMEOUTS:
        return ROUTE_TIMEOUTS[key]
    for (prefix, verb), pattern, bound in ROUTE_TIMEOUT_PATTERNS:
        if prefix == key[0] and verb == key[1] and pattern.fullmatch(key[2]):
            return bound
    return DEFAULT_TIMEOUT


def _wants_json() -> bool:
    accept = request.headers.get("Accept", "")
    return request.is_json or ("application/json" in accept and "text/html" not in accept)


def _timed_out(portal_prefix: str, path: str) -> Response:
    """An honest 504 when the backend did not answer in time: it may still be
    working, and may still finish (and, for an agent turn, be paid for).
    Nothing was retried. JSON for a JSON caller (Confer reads ``reply``), HTML
    otherwise."""
    seconds = _route_timeout(portal_prefix, path, request.method)[1]
    message = (f"No answer within {seconds} s. It may still be working, and may still finish; "
               "nothing was retried. Reload in a minute to check.")
    if _wants_json():
        return Response(json.dumps({"error": "timeout", "message": message, "reply": message}),
                        status=504, content_type="application/json")
    return Response(f"<h2>Still working</h2><p>{message}</p>", status=504, content_type="text/html")


def _backend_error() -> Response:
    message = "The app's answer could not be read. Nothing was retried."
    if _wants_json():
        return Response(json.dumps({"error": "backend_error", "message": message, "reply": message}),
                        status=502, content_type="application/json")
    return Response(f"<h2>Backend error</h2><p>{message}</p>", status=502, content_type="text/html")
