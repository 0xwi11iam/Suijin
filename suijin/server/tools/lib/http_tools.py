"""HTTP request engine, file I/O, and vulnerability patching tools."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

# verify=False is deliberate in a security tool (TLS-mismatch probing),
# but the warning it prints per request goes to stderr, which no live
# display owns — it tears the strip and floods the daemon run log. Boot
# suppresses this via init_runtime; this module ALSO suppresses it so
# any import path (tests, tools, verbs) stays quiet.
with contextlib.suppress(Exception):  # noqa: BLE001 — never break import
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _base_dir():
    from suijin.server.platform.lib.runtime import BASE_DIR

    return BASE_DIR


def _session():
    """HTTP session (honours a monkeypatched module attr)."""
    v = globals().get("global_session")
    if v is not None:
        return v
    from suijin.server.platform.lib.runtime import global_session

    return global_session


def __getattr__(name):
    if name == "global_session":
        return _session()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _truncate(text):
    from suijin.server.platform.lib.runtime import truncate

    return truncate(text)


def _ws():
    """Platform workspace accessors, resolved lazily (module boundary rule)."""
    from suijin.server.platform.lib import workspace

    return workspace


def http_request(method, url, headers=None, body="", credential=""):
    """Advanced Browser Mimicry Engine with session awareness and rate limiting.

    credential="name" — THE documented handoff: loads the named credential
    from the store and injects it (Authorization: Bearer for tokens, Cookie
    for cookies, basic auth for user/pass). The guidance has referenced
    this param since the auth rework; it didn't exist (lying-doc bug) and
    the model pasted literal tokens into headers instead — the exact
    FLAG{...}-in-every-call anti-pattern from the live run."""
    try:
        req_headers = dict(headers) if headers else {}
        _cred_note = ""
        if str(credential or "").strip() and str(credential).strip().lower() not in ("none", "null", "unauthenticated", "anon"):
            import json as _json

            from suijin.modules.credential_store.main import creds_get

            with contextlib.suppress(Exception):
                rec = _json.loads(creds_get(str(credential).strip()))
                val = str(rec.get("value", ""))
                ctype = str(rec.get("type", "")).lower()
                if val:
                    if "cookie" in ctype or val.count("=") > 1 and val.count(";") >= 1 and " " not in val:
                        req_headers.setdefault("Cookie", val)
                    elif rec.get("username"):
                        import base64 as _b64

                        basic = _b64.b64encode(f"{rec.get('username')}:{val}".encode()).decode()
                        req_headers.setdefault("Authorization", f"Basic {basic}")
                    else:
                        req_headers.setdefault("Authorization", f"Bearer {val}")
                    _cred_note = f"\n[credential: {credential} ({ctype or 'token'}) injected]"

        # TRANSPORT GUARDRAILS (network-layer, not prompt-layer — the
        # review's point: scope and destructiveness enforced at the
        # socket, not the system prompt). Runs before anything else.
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib.transport_guards import guard

            blocked = guard(url, method)
            # merge per-program identity headers the guard resolved
            from suijin.server.tools.lib.transport_guards import _PENDING_IDENTITY
            if _PENDING_IDENTITY:
                req_headers.update(dict(_PENDING_IDENTITY))
                _PENDING_IDENTITY.clear()
            if blocked and blocked.startswith("BLOCKED"):
                return blocked
            # THROTTLED absorbs inline (the guard already slept)

        # Rate limit check
        from suijin.server.tools.lib.session_aware import get_session, is_rate_limited, record_response

        if is_rate_limited(url):
            return f"RATE LIMITED: Target {url} is throttling requests. Wait and retry with jitter."

        # NOTE: do NOT re-assign req_headers from `headers` here. A prior
        # version did (`req_headers = headers if headers else {}`) which
        # wiped the credential block's Cookie/Authorization injection —
        # every authenticated http_request went out bare while the
        # docstring promised the handoff worked. req_headers is already
        # dict(headers) + credential injection from above; the stealth
        # block below uses setdefault and preserves it. (2026-11-06,
        # caught by the local echo-server bridge test)
        # Stealth identity (v5.1): one sticky realistic browser per
        # process, full header set. Caller-supplied headers always win.
        try:
            from suijin.server.platform.lib.stealth import browser_identity, pace

            for k, v in browser_identity().items():
                req_headers.setdefault(k, v)
            pace()  # burst limiter — manual probes pay 0s, bursts get spaced
        except Exception:  # noqa: BLE001 — stealth never breaks a request
            default_headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Upgrade-Insecure-Requests": "1",
            }
            for k, v in default_headers.items():
                req_headers.setdefault(k, v)

        # Track session cookies
        session = get_session(url)
        if session.get_cookie_string():
            req_headers["Cookie"] = session.get_cookie_string()

        resp = _session().request(
            method=method.upper(),
            url=url,
            headers=req_headers,
            data=body,
            timeout=20,
            verify=False,
            allow_redirects=True,
        )
        record_response(url, resp.status_code, dict(resp.headers))
        session.update_from_response(dict(resp.headers), resp.text)
        session.touch()

        # Render cookies by ITERATION, never dict(jar): after a redirect a
        # CDN can set the same name on two domains (Akamai's ak_bmsc on
        # nvidia.com AND www.nvidia.com), and dict() indexes the jar by
        # name, which raises CookieConflictError — discarding a response
        # that had already succeeded.
        _cookies = "; ".join(f"{c.name}={c.value}" for c in _session().cookies)

        out = [
            f"Status: {resp.status_code}",
            f"Headers: {dict(resp.headers)}",
            f"Cookies: {_cookies}",
            f"Body:\n{resp.text}",
        ]
        if resp.status_code == 403:
            out.append(
                "Note: 403 Forbidden — the bypass_403 tool can battery-test path/header/method variants on this URL."
            )
        return _truncate("\n".join(out) + _cred_note)
    except Exception as e:
        return f"HTTP Error: {str(e)}"


def apply_patch(vulnerability, file_path="lab.py"):
    """Apply a pre-defined security patch to the target file."""
    # THE PATH IS JAILED (operator 2026-12-19): it reads AND rewrites an existing
    # file at an agent-supplied path, so it goes through the same floor the other
    # writers do. The lab default stays relative (resolved against the base dir).
    from suijin.server.confinement import jail_path

    _raw = Path(str(file_path)).expanduser()
    full_path = jail_path(_raw if _raw.is_absolute() else _base_dir() / _raw)
    if not full_path.exists():
        return f"Error: {file_path} not found."

    code = full_path.read_text(encoding="utf-8", errors="ignore")
    patched = False
    import re as _re

    vuln = vulnerability.lower()

    if vuln in ["sqli", "sql injection", "sql_injection"]:
        # Try exact match first, then regex fallback
        old_login = "query = f\"SELECT * FROM users WHERE username='{username}' AND password='{password}'\""
        new_login = 'query = "SELECT * FROM users WHERE username=? AND password=?"'
        if old_login in code:
            code = code.replace(old_login, new_login)
            code = code.replace("cur = db.execute(query)", "cur = db.execute(query, (username, password))")
            patched = True
        else:
            # Regex fallback: find f-string SQL patterns and parameterize them
            sqli_pattern = _re.compile(
                r'(?:query|sql|q)\s*=\s*f["\'].*?SELECT.*?\{.*?\}.*?["\']', _re.IGNORECASE | _re.DOTALL
            )
            matches = sqli_pattern.findall(code)
            for match in matches:
                comment = f"# [SUIJIN PATCH] Original vulnerable query: {match[:80]}...\n# Replace with parameterized query: cursor.execute(sql, (param1, param2))"
                code = code.replace(match, comment + "\n" + match, 1)
                patched = True

    elif vuln in ["command injection", "command_injection", "cmdi"]:
        # Fix command injection in /ping_exec
        old_cmd = 'cmd = f"ping -c 2 {host}"'
        new_cmd = 'cmd = ["ping", "-c", "2", host]'
        if old_cmd in code:
            code = code.replace(old_cmd, new_cmd)
            code = code.replace(
                "output = subprocess.check_output(cmd, shell=True, stderr=subprocess.STDOUT, timeout=5)",
                "output = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=5)",
            )
            patched = True

    elif vuln in ["ssrf", "lfi", "file inclusion"]:
        # Fix SSRF/LFI in /webhook_fetch
        old_lfi = '''if url.startswith("file://"):
        path = url[7:]
        with open(path, 'r') as f:
            return f"<pre>{f.read()}</pre>"'''
        new_lfi = '''if url.startswith("file://") or url.startswith("file:"):
        return "Error: File protocol not allowed for security reasons."
    if re.match(r'https?://(127\\.|10\\.|192\\.168\\.|172\\.(1[6-9]|2[0-9]|3[0-1])|0\\.0\\.0\\.0|localhost)', url):
        return "Error: Internal/private addresses are not allowed."'''
        if old_lfi in code:
            code = code.replace(old_lfi, new_lfi)
            patched = True

    elif vuln in ["ssti", "template injection"]:
        # Fix SSTI in /set_announcement
        old_ssti = 'template = "<h2>Announcement:</h2>" + msg\n    return render_template_string(template)'
        new_ssti = "safe_msg = msg.replace('{{', '').replace('}}', '').replace('{%', '').replace('%}', '')\n    return f\"<h2>Announcement:</h2>{safe_msg}\""
        if old_ssti in code:
            code = code.replace(old_ssti, new_ssti)
            patched = True

    elif vuln in ["idor", "xss", "stored xss", "idor_xss"]:
        # Fix IDOR in /profile
        old_profile = 'def profile(user_id):\n    cur = db.execute(f"SELECT * FROM users WHERE id={user_id}")'
        new_profile = "def profile(user_id):\n    if 'user_id' not in session or session['user_id'] != user_id:\n        return \"Access denied\", 403\n    cur = db.execute(\"SELECT * FROM users WHERE id=?\", (user_id,))"
        if old_profile in code:
            code = code.replace(old_profile, new_profile)
            patched = True

        # Fix Stored XSS in /comment
        old_xss = "db.execute(f\"INSERT INTO comments (user_id, text) VALUES ({user_id}, '{text}')\")"
        new_xss = 'import html as html_module\n    safe_text = html_module.escape(text)\n    db.execute("INSERT INTO comments (user_id, text) VALUES (?, ?)", (user_id, safe_text))'
        if old_xss in code:
            code = code.replace(old_xss, new_xss)
            patched = True

    else:
        return f"Unknown vulnerability type: {vulnerability}. Supported: sqli, cmdi, ssrf, ssti, xss, idor_xss"

    if patched:
        full_path.write_text(code, encoding="utf-8")
        return f"Patched {file_path} for {vulnerability}"
    else:
        return f"Could not find exact vulnerable pattern for {vulnerability} in {file_path}. The file may already be patched or use different code. Consider manual review."


def _resolve_target(file_path):
    """Resolve a tool path: expand ~, enforce the workspace boundary,
    and NEVER raise (tool contract: errors are return strings)."""
    try:
        expanded = Path(os.path.expanduser(str(file_path)))
        return _ws().resolve_workspace_path(expanded), None
    except PermissionError as e:
        return None, (
            f"Error: {e} Files outside the workspace can be copied to /tmp/ first "
            "(e.g. via the shell) and read from there."
        )
    except Exception as e:
        return None, f"Error resolving path '{file_path}': {e}"


def read_file(file_path):
    """Read a file — jail-symmetric with write_file: paths outside the
    engagement mirror under the agent's home/ (the same mapping the write
    used), relative paths resolve against home/. Operator surfaces
    (skills/, prompts/) pass through.

    HANG GUARD (2026-10-29, long-standing field bug): read_text() on a
    FIFO/device/socket blocks FOREVER — no timeout exists for a blocking
    open on a special file — and the operator had to interject to break
    the loop. Non-regular files are refused with an honest error; huge
    files read head+tail instead of loading entirely."""
    import stat as _stat

    from suijin.server.confinement import jail_path

    target = jail_path(file_path)
    if not target.exists():
        return f"Error: File not found: {target}"
    try:
        mode = target.stat().st_mode
    except OSError as e:
        return f"Error reading file: {e}"
    if not _stat.S_ISREG(mode):
        kind = (
            "directory"
            if _stat.S_ISDIR(mode)
            else "FIFO/named pipe"
            if _stat.S_ISFIFO(mode)
            else "device"
            if _stat.S_ISCHR(mode) or _stat.S_ISBLK(mode)
            else "socket"
            if _stat.S_ISSOCK(mode)
            else "non-regular file"
        )
        return (
            f"Error: {target} is a {kind} — reading it would block forever. "
            "If a tool's stream output lands there, consume it with "
            "execute_terminal (e.g. `cat <fifo> &`) instead of read_file."
        )
    try:
        size = target.stat().st_size
        if size > 2_000_000:  # 2MB — head+tail, never load it all
            head_n, tail_n = 30_000, 15_000  # fits the 50k result cap
            with open(target, encoding="utf-8", errors="ignore") as fh:
                head = fh.read(head_n)
            with open(target, "rb") as fh:
                fh.seek(max(0, size - tail_n))
                tail = fh.read().decode("utf-8", errors="ignore")
            return _truncate(
                head + f"\n\n[… {size - head_n - tail_n} bytes omitted mid-file ({size} total) …]\n\n" + tail
            )
        return _truncate(target.read_text(encoding="utf-8", errors="ignore"))
    except Exception as e:
        return f"Error reading file: {e}"


def write_file(file_path, content):
    """Write content to a file — JAILED to the engagement folder: paths
    outside mirror under the agent's home/ (the write always succeeds,
    never escapes). Operator surfaces (skills/, prompts/) pass through."""
    from suijin.server.confinement import jail_path

    jailed = jail_path(file_path)
    target = jailed
    # /TMP SELF-HEALING (2026-10-10, reddit run): the browser MCP writes
    # scratch to literal /tmp; read_file jails to engagement home. When the
    # jailed path doesn't exist but the LITERAL path does, copy it in —
    # the agent shouldn't burn turns learning the jail mapping.
    if not target.exists():
        import shutil as _shutil

        literal = Path(str(file_path))
        # HANG GUARD: copy2 from a FIFO/device blocks forever — only copy
        # REGULAR files in the self-heal path.
        import stat as _stat

        with contextlib.suppress(OSError):
            if (
                literal.is_absolute()
                and literal.exists()
                and str(literal).startswith("/tmp/")
                and _stat.S_ISREG(literal.stat().st_mode)
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                _shutil.copy2(str(literal), str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.write_text(str(content), encoding="utf-8")
        rel = target.relative_to(_ws().WORKSPACE_DIR) if str(target).startswith(str(_ws().WORKSPACE_DIR)) else None
        loc = f"suijin_agent/{rel}" if rel else str(target)
        # ABSOLUTE path first — the shell cwd is the engagement home and the
        # workspace-relative label had to be hand-translated (a live field run
        # mistranslated it twice and lost two iterations to path bugs)
        return f"File written: {target}\nWorkspace label: {loc}"
    except Exception as e:
        return f"Error writing file: {e}"
