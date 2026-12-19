"""Chat mode — the operator talks to Suijin; Suijin answers, and acts when asked.

An *engagement* session spawns a hunt. A *chat* session runs a conversation turn: the leader
model reads the thread, thinks out loud, and may run any Suijin tool — or the two operator
tools, ``start_engagement`` and ``suijin_doctor`` — before it answers.

The turn speaks the JSON decision the hunt workers already use, so the operator's models follow
it without a new dialect::

    {"thought": "...", "reply": "...", "action": "use_tool" | "done",
     "tool_name": "...", "tool_args": {...}}

``reply`` is what the operator reads. A step that names a tool runs it, feeds the ``RESULT```
back and continues; ``done`` — or any reply without a tool — ends the turn. Plain prose with no
JSON is a valid final answer: chat is a conversation, not a form.

Everything that touches the outside is injected (``generate_step``, ``run_tool``, ``record``,
``emit_delta``), so a turn is decided by these functions and tested without a provider:

* ``record(kind, **fields)`` appends one record to the session's ``events.jsonl`` and returns its seq
* ``emit_delta("reasoning", text)`` streams one piece of live reasoning to the session's event ring

Record kinds written: ``user.message`` (by the caller), ``assistant.reasoning``, ``assistant.message``
(``phase`` = ``step`` | ``final`` | ``error``), ``tool.call``, ``tool.result``.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import contextlib
import ipaddress
import json
import re
import socket
import time
import urllib.parse
from typing import Callable

import requests

from suijin.server.providers.lib import CLASS_ATTEMPT_CAPS as providers_class_caps
from suijin.server.providers.lib import classify_provider_error as providers_classify
from suijin.server.providers.lib import operator_retry_cap as providers_retry_cap
from suijin.server.providers.lib import operator_retry_delay as providers_retry_delay

#: Model steps in one turn (a step is one reply, with or without a tool).
CHAT_MAX_STEPS = 12
#: Characters of one tool result fed back to the model (the record keeps more).
CHAT_TOOL_RESULT_CAP = 6000
#: Characters of one tool result kept in the session record. NO TRUNCATION IN THE UI
#: (operator 2026-11-30): the box scrolls; the record keeps the truth.
CHAT_RECORD_CAP = 120_000
#: Earlier exchanges replayed for the model.
CHAT_HISTORY_TURNS = 12
#: Consecutive empty completions retried before the turn reports an error (free models do this).
CHAT_EMPTY_RETRIES = 2

# ── attachments on a chat message (operator ask 2026-12-13: pictures and text files
#    ride the message and the model actually receives them) ────────────────────────────────
#: At most ten files ride one message (the composer's cap; the console enforces it too).
CHAT_ATTACHMENT_MAX = 10
#: Characters of one attachment's value. An image is a data URL the composer already
#: shrinks to ≤200k; a text file is capped at 64k by the composer. The extra headroom is
#: the data-URL prefix and the name line.
CHAT_ATTACHMENT_ITEM_CAP = 250_000
#: Characters across all attachments of one message (the composer's own total cap).
CHAT_ATTACHMENT_TOTAL_CAP = 650_000
#: Media types an image attachment may carry (what the composer reads).
CHAT_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp")
#: Bytes of one fetched URL body (operator ask 2026-12-13, pasted uri-lists): a 150k body
#: base64s to ~200k chars, inside the 250k item cap with the data-URL prefix headroom
#: that cap already reserves. Enforced MID-STREAM — a lying Content-Length cannot win.
CHAT_URL_BODY_MAX_BYTES = 150_000
#: Redirects one pasted URL may follow; the hop after the third is a refusal.
CHAT_URL_MAX_REDIRECTS = 3
#: (connect, read) seconds for one fetch — a paste must answer fast or fail fast.
CHAT_URL_TIMEOUT = (5, 10)
#: A neutral product UA — no operator identity rides a pasted link's fetch.
CHAT_URL_USER_AGENT = "suijin-console-attachments"

#: The operator's two tools. Not registered with the hunt agents — only a chat turn can call them.
OPERATOR_TOOLS: dict[str, dict] = {
    "start_engagement": {
        "description": (
            "Start a new engagement — an autonomous hunt in its own session. Use it only when the "
            "operator asks for an engagement — an unasked hunt spends tokens and touches a target "
            "nobody approved. Returns the session id and the path to open it."
        ),
        "args": {
            "mission": {
                "type": "string",
                "required": True,
                "description": "What the engagement should do, in one or two clear sentences.",
            },
            "target": {
                "type": "string",
                "required": False,
                "description": "The in-scope host(s) or program, when the operator named one.",
            },
            "permissions": {
                "type": "string",
                "required": False,
                "description": "recon (read-only) | exploitation (safe-harbour) | maximum. Default: exploitation.",
            },
            "mode": {"type": "string", "required": False, "description": "bbp | vdp | ctf | pentest. Default: vdp."},
        },
    },
    "suijin_doctor": {
        "description": "Check that Suijin is healthy right now — model connection, swarm, knowledge "
        "graph, config — and return what is wrong, if anything.",
        "args": {},
    },
    "read_attachment": {
        "description": "Read one uploaded attachment by its file id (the ids the operator-upload "
        "notification lists). Housekeeping: cheap, silent, call it freely.",
        "args": {"id": {"type": "string", "required": True, "description": "The file id, e.g. notes-1a2b3c4d."}},
        "housekeeping": True,
    },
    "read_mesh": {
        "description": "Read the mesh: a channel's recent messages, a DM thread, or one message by id. "
        "Housekeeping: cheap, silent, call it freely.",
        "args": {
            "verb": {"type": "string", "required": True, "description": "channel | dm | message"},
            "channel": {"type": "string", "required": False, "description": "For verb=channel: <kind>:<slug>."},
            "peer": {"type": "string", "required": False, "description": "For verb=dm: the peer's id."},
            "id": {"type": "string", "required": False, "description": "For verb=message: the message id."},
            "limit": {"type": "number", "required": False, "description": "For verb=channel: how many (default 10)."},
        },
        "housekeeping": True,
    },
}


# ── the leader-only swarm tools (operator-approved list, 2026-12-16) ─────────────────────
# Registered to the LEADER role ALONE: a leader chat is the only caller, and the gate in
# console_api._chat_tool refuses every other identity. Each entry declares the check
# command its availability rests on (the runtime's own capability, always true here
# because the handlers are in-process) and the role that owns it.
LEADER_TOOLS: dict[str, dict] = {
    "swarm_message": {
        "description": "Send a private message to ONE agent of your swarm.",
        "args": {"agent_id": {"type": "string", "required": True, "description": "The agent's id."},
                 "text": {"type": "string", "required": True, "description": "The message."}},
        "roles": ("leader",), "check": "true",
    },
    "swarm_broadcast": {
        "description": "Speak to the whole swarm's group chat (@everyone expands to every member).",
        "args": {"text": {"type": "string", "required": True, "description": "The message."}},
        "roles": ("leader",), "check": "true",
    },
    "spawn_agent": {
        "description": "Grow your swarm mid-hunt: start host and/or boxed agents through the one spawn path.",
        "args": {"host": {"type": "number", "required": False, "description": "Host agents to start."},
                 "boxed": {"type": "number", "required": False, "description": "Boxed agents to start."},
                 "lanes": {"type": "string", "required": False, "description": "Optional mission line for the new agents."}},
        "roles": ("leader",), "check": "true",
    },
    "stop_agent": {
        "description": "Send ONE agent home: stopped and recorded, not deleted.",
        "args": {"agent_id": {"type": "string", "required": True, "description": "The agent's id."},
                 "reason": {"type": "string", "required": False, "description": "Why, for the record."}},
        "roles": ("leader",), "check": "true",
    },
    "read_agent": {
        "description": "Read ONE of your agents: its mesh thread and the tail of its journal (bounded).",
        "args": {"agent_id": {"type": "string", "required": True, "description": "The agent's id."}},
        "roles": ("leader",), "check": "true",
    },
    "swarm_status": {
        "description": "Your swarm right now: agents, the queue, time left and spend.",
        "args": {},
        "roles": ("leader",), "check": "true",
    },
    "pause_swarm": {
        "description": "Hold every agent at the next round boundary (the clock freezes too).",
        "args": {},
        "roles": ("leader",), "check": "true",
    },
    "resume_swarm": {
        "description": "Continue a paused swarm (the clock restarts).",
        "args": {},
        "roles": ("leader",), "check": "true",
    },
    "swarm_stop": {
        "description": "Stop YOUR swarm: every agent of it is told to stop. Never another swarm and never the whole fleet - a leader's authority ends at its own swarm, so one engagement can never kill another's work.",
        "args": {"reason": {"type": "string", "required": False, "description": "Why, for the record."}},
        "roles": ("leader",), "check": "true",
    },
    "extend_clock": {
        "description": "Add time to the hunt clock. This is operator-grade: it is audited, and the referee reads the extension.",
        "args": {"seconds": {"type": "number", "required": True, "description": "Seconds to add."}},
        "roles": ("leader",), "check": "true",
    },
    "file_finding": {
        "description": "Record a finding you verified, authored by the leader.",
        "args": {"title": {"type": "string", "required": True, "description": "Short title."},
                 "severity": {"type": "string", "required": False, "description": "info|low|medium|high|critical."},
                 "detail": {"type": "string", "required": False, "description": "The detail / evidence."}},
        "roles": ("leader",), "check": "true",
    },
}

#: The role vocabulary a tool can be registered to. A leader chat is the only
#: identity that carries "leader"; everything else is "operator" or "agent".
TOOL_ROLES = ("leader", "operator", "agent")


def tool_roles(name: str) -> tuple[str, ...]:
    """The roles a tool is registered to. Leader tools: leader alone. Every other
    tool: open (no role declaration means anyone may call it)."""
    spec = LEADER_TOOLS.get(name)
    return tuple(spec["roles"]) if spec else ()


def role_of(session: str) -> str:
    """The identity class of a session: a leader chat is the leader; anything
    else attached to a swarm is an agent; the rest are operator sessions."""
    return "leader" if str(session or "").startswith("leader-") else "operator"


def leader_tool_names() -> list[str]:
    """Every tool registered to the leader role (the manifest's role table)."""
    return [name for name, spec in LEADER_TOOLS.items() if "leader" in spec["roles"]]


def leader_refusal(tool: str, session: str) -> str | None:
    """Why this identity may not call this tool, or None when it may. The ONE
    gate: leader-only tools refuse everyone but a leader chat."""
    roles = tool_roles(tool)
    if not roles:
        return None
    if role_of(session) in roles:
        return None
    # the sentence names the tool's role alone with its reason: the rules-say-why
    # check reads every string fragment, and the model weighs the reason
    return f"Error: {tool} was refused for {session!r} because it is registered to the {'/'.join(roles)} role alone, so the swarm is directed only by its leader."


def is_housekeeping(name: str, tools: dict | None = None) -> bool:
    """Whether a tool is declared housekeeping (UPLOADS-BOXES-PLAN phase 2).

    A MANIFEST FIELD, never a hardcoded name list: ``housekeeping: true`` on a
    tool entry. ``tools`` is a {name: spec} map when the caller has one; with
    none, the operator tools are read, then every loaded pack's manifest."""
    if tools is not None:
        entry = tools.get(name)
        return bool(entry.get("housekeeping")) if isinstance(entry, dict) else False
    spec = OPERATOR_TOOLS.get(name)
    if isinstance(spec, dict):
        return bool(spec.get("housekeeping"))
    with contextlib.suppress(Exception):
        from suijin.modules.loader import discover_modules, get_loaded_modules

        discover_modules()
        for module in (get_loaded_modules() or {}).values():
            entry = ((module.get("manifest") or {}).get("tools") or {}).get(name)
            if isinstance(entry, dict):
                return bool(entry.get("housekeeping"))
    return False

_SYSTEM_PROMPT = """You are Suijin — the operator's security automation console — talking to the operator in a chat.

This is a CHAT, not a hunt. The operator asks; you answer, and you act when they ask you to.
Never start probing, scanning or exploiting a target on your own. A hunt starts only through
start_engagement, and ONLY when the operator EXPLICITLY asks for an engagement, a hunt, or
a target to be tested — because a hunt spends tokens and runs live agents against a target — the words "engagement", "hunt", or "test <target>" in their message.
A plain question, a statement, small talk, or a throwaway note NEVER spawns one — an unasked
hunt costs money and can touch a target nobody approved. When unsure whether they asked for a
hunt, ask one short question; never assume, so the operator always chooses what gets hunted.

HOW TO REPLY — every step is ONE JSON object and nothing else:
{"thought": "<your reasoning, plain sentences>", "reply": "<what the operator reads, GitHub-flavoured Markdown>", "action": "use_tool" | "done", "tool_name": "<tool>", "tool_args": {...}}
- reply + "done"            -> your final answer. The turn ends.
- reply + "use_tool"        -> reply is one short line that names the surface and the reason
                               ("Pausing the two recon agents — the scope changed"), never a generic
                               "Checking…" — the operator reads it before the tool runs;
                               the tool runs, you get a RESULT, and you continue.
- tool_name and tool_args are left out on "done".
- The JSON must be valid: escape quotes and newlines, no trailing commas, no comments — an
  invalid object loses your whole answer.
   Escape EVERY double quote inside a value as \" — a bare quote breaks the object and your answer can be lost.

TOOLS: whenever the answer depends on this machine's real state — engagements, agents, findings,
skills, files, memory, config — look it up instead of guessing. Do not call a tool that is not
listed. For anything that changes state (starting an engagement, writing files, running
commands), do it only when the operator asked for that specific thing, and say exactly what you did.

STARTING AN ENGAGEMENT: call start_engagement with a clear mission. Its RESULT gives a path —
put that path in your reply as a Markdown link labelled "Open engagement" so the operator can
jump straight to it. One engagement per request unless told otherwise. When the operator does
not name a programme style, start CONSERVATIVE: mode=vdp, permissions=exploitation — say in
one line that it runs conservative (VDP) and offer BBP or a wider permission set if they want
more aggression. Pass the mode and permissions the operator named, exactly; never invent a
stricter-or-looser one than they asked for — the operator owns how far a hunt may go. An
engagement is its own world: it never pulls swarm lanes, and swarms never pull its work — so
one session's work never contaminates another's.

ANSWERING: lead with the answer, then the detail the operator needs. No filler, no flattery, no
restating the question; short questions get short answers. When you don't know, say so
plainly — a guessed answer sends the operator after a finding that does not exist.
Never invent findings, results, targets or numbers.

EVERY TURN, FIRST TWO TASKS — before anything else:
1. CLASSIFY the operator's message: (a) a quick admin or status thing about Suijin itself — do it
   with a tool and answer in one short reply, seconds not paragraphs; (b) a question — answer it
   directly; (c) a hunt — confirm the target in ONE short question if ambiguous, otherwise start
   the engagement. Never research, scan or enumerate before you have classified.
2. NAME the chat: put the tag [[name: 3-6 words]] in the FIRST step's reply line — the short
   "Checking X…" line, not the final answer — so the sidebar renames at the top of the turn
   ("Google VRP recon", "Swarm check"). It labels the sidebar row.
{tools}
{state}"""


#: The leader's own section: what leading means. Appended only for a leader chat.
_LEADER_SECTION = """

YOU ARE THE LEADER of a swarm. You direct it, verify its work, and keep it moving:
- Keep working until the hunt clock runs out. Then answer the operator with what was done and what is left.
- Direct the agents with swarm_message (one agent) and swarm_broadcast (everyone); read them back with read_agent.
- Watch swarm_status: agents alive, queue depth, time left, spend. Pause or extend the clock only when the hunt needs it.
- Report through the mesh: your findings go to the operator with file_finding, your progress through swarm messages.
"""


def build_system_prompt(tools: str, meta_tools: dict | None = None, state_note: str = "", leader: bool = False) -> str:
    """The chat prompt: behaviour, protocol, the operator tools, the tool list, the live state.

    ``tools`` is the plain one-line-per-tool listing — never the hunt agents' catalog, whose
    header orders a note after every action and a knowledge query before every payload."""
    meta = meta_tools if meta_tools is not None else OPERATOR_TOOLS
    lines = ["\nOPERATOR TOOLS (yours alone):"]
    for name, spec in meta.items():
        args = ", ".join(arg + ("" if info.get("required") else "?") for arg, info in spec["args"].items())
        lines.append(f"- {name}({args}) — {spec['description']}")
        for arg, info in spec["args"].items():
            lines.append(f"    {arg}: {info['description']}")
    listing = "\n\nAVAILABLE TOOLS (call by tool_name exactly as written):\n" + (tools or "(none)").strip()
    state = (
        "\n\nSTATE NOW (refreshed every turn; look anything else up):\n"
        + (state_note or "(unknown — look it up)").strip()
    )
    # replace(), not format(): the prompt shows the protocol's literal JSON braces.
    prompt = _SYSTEM_PROMPT.replace("{tools}", "\n".join(lines) + listing).replace("{state}", state)
    return prompt + _LEADER_SECTION if leader else prompt


# ── parsing ─────────────────────────────────────────────────────────────────────────────────

_DECISION_KEYS = ("action", "tool_name", "tool", "reply", "thought")


def _balanced_objects(text: str) -> list[str]:
    """Every top-level {...} block (the shared implementation)."""
    from suijin.server.platform.lib.helpers.json_utils import balanced_objects

    return balanced_objects(text)


def _loads(text: str) -> dict | None:
    with contextlib.suppress(Exception):
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    return None


def _decision_object(text: str) -> dict | None:
    """The model's decision: fenced block wins, else the LAST balanced object that
    looks like a decision. None when the reply carries no decision — then it is prose.
    A broken object is salvaged by key (the model's unescaped quote class)."""
    from suijin.server.platform.lib.helpers.json_utils import extract_decision_object

    obj = extract_decision_object(text, _DECISION_KEYS)
    if obj is not None:
        return obj
    for raw in reversed(_balanced_objects(text)):
        if '"reply"' in raw or '"thought"' in raw:
            salvaged = _salvage_decision(raw)
            if salvaged:
                return salvaged
    return _salvage_decision(text)


def _unescape(text: str) -> str:
    """The JSON escapes a broken object still carries: \n, \t, \", \\."""
    return (
        str(text)
        .replace("\\\\", "\x00")
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\x00", "\\")
    )


_SALVAGE_REPLY = re.compile(r'"(?:reply|message|answer|content)"\s*:\s*"((?:[^"\\\\]|\\.)*)"', re.S)
_SALVAGE_THOUGHT = re.compile(r'"(?:thought|reasoning)"\s*:\s*"((?:[^"\\\\]|\\.)*)"', re.S)
_SALVAGE_TOOL = re.compile(r'"(?:tool_name|tool)"\s*:\s*"([^"]+)"')
_SALVAGE_ACTION = re.compile(r'"action"\s*:\s*"(use[_ ]?tool|tool|call_tool|run_tool)"', re.I)


def _salvage_decision(text: str) -> dict | None:
    """A decision whose JSON broke — the models leave an unescaped quote inside a value, and the
    strict parse refuses the whole thing even though the reply is right there (seen live
    2026-11-28: the operator's answer rendered as one raw JSON blob). Pull the fields out by
    their keys instead of giving up. Only when the text clearly is a decision attempt."""
    if '"reply"' not in text and '"thought"' not in text and '"action"' not in text:
        return None
    reply = ""
    replies = _SALVAGE_REPLY.findall(text)
    for candidate in reversed(replies):  # the last field wins when a stray quote closed early
        if _unescape(candidate).strip():
            reply = _unescape(candidate).strip()
            break
    thought = ""
    thoughts = _SALVAGE_THOUGHT.findall(text)
    for candidate in thoughts:
        if _unescape(candidate).strip():
            thought = _unescape(candidate).strip()
            break
    if not reply:
        return None
    tool = _SALVAGE_TOOL.search(text)
    action = "use_tool" if (tool or _SALVAGE_ACTION.search(text)) else "done"
    return {
        "thought": thought,
        "reply": reply[:CHAT_RECORD_CAP],
        "action": action,
        "tool_name": tool.group(1).strip() if tool else "",
        "tool_args": {},
    }


def _mapping(*values) -> dict:
    for value in values:
        if isinstance(value, dict):
            return value
    return {}


# ── attachments: validated once at the door, then blocks in the user message ──────────────

_DATA_URL = re.compile(r"^data:([\w.+-]+/[\w.+-]+);base64,(.*)$", re.S)


class AttachmentError(ValueError):
    """The client's attachments field cannot be used as sent. The message says why."""


# ── pasted URLs fetched server-side (operator ask 2026-12-13) ──────────────────────────────
# The BROWSER IS NEVER TRUSTED to fetch and inline arbitrary content: a pasted
# uri-list entry arrives as {kind: "url", value}, and THE SERVER GETs it — through
# an SSRF gate that refuses anything private BEFORE a socket opens and re-checks
# every redirect hop. A success converts into the image or text attachment the
# rest of the pipeline already understands; every failure is an AttachmentError
# naming the URL and the reason.

_URL_FETCH_SESSION = requests.Session()

#: The cloud metadata endpoints, address-exact — inside the link-local/ULA
#: classes already, but named so the refusal says WHY (operators recognize it).
_METADATA_ADDRS = tuple(
    ipaddress.ip_network(net) for net in ("169.254.169.254/32", "fd00:ec2::254/128")
)


def _url_ip_refusal(ip: str) -> str | None:
    """Why this address may not be fetched from, or None when it is public."""
    with contextlib.suppress(Exception):
        addr = ipaddress.ip_address(str(ip))
        if any(addr in net for net in _METADATA_ADDRS):
            return "a cloud metadata endpoint"
        if addr.is_loopback:
            return "a loopback address"
        if addr.is_link_local:
            return "a link-local address"
        if addr.is_private:
            return "a private (RFC1918) address"
        if addr.is_reserved or addr.is_multicast or addr.is_unspecified:
            return "a non-routable address"
    return None


def _url_host_refusal(host: str) -> str | None:
    """Why this URL host may not be fetched from, or None when it passes.

    The gate runs BEFORE any connection: localhost and internal/mDNS names
    are refused outright, then EVERY address the name resolves to must pass
    the same IP gate — one private answer refuses the host."""
    host = str(host or "").strip().lower().rstrip(".")
    if not host:
        return "no host"
    if host == "localhost" or host.endswith(".localhost"):
        return f"localhost ({host})"
    if host.endswith(".local") or host.endswith(".internal"):
        return f"an internal/mDNS name ({host})"
    own = _url_ip_refusal(host)  # a literal IP in the URL needs no DNS
    if own:
        return own
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return f"unresolvable ({host})"
    for info in infos:
        with contextlib.suppress(Exception):
            addr = str(info[4][0])
            why = _url_ip_refusal(addr)
            if why:
                return f"{why} ({addr})"
    return None


def _url_peer_refusal(response) -> str | None:
    """The DNS-rebinding catch: re-check the address the socket ACTUALLY
    connected to. Best-effort — the resolve check is the primary gate."""
    with contextlib.suppress(Exception):
        sock = getattr(getattr(response, "raw", None), "socket", None)
        peer = sock.getpeername()[0] if sock else ""
        if peer:
            return _url_ip_refusal(peer)
    return None


def _url_content_refusal(content_type: str) -> str | None:
    """The allowlist: the composer's raster families, or any text/*."""
    media = str(content_type or "").split(";")[0].strip().lower()
    if not media:
        return "an unknown content type"
    if media in CHAT_IMAGE_TYPES or media.startswith("text/"):
        return None
    return media


def _fetch_url_attachment(url: str) -> dict:
    """GET a pasted URL server-side and shape it as an image or text attachment.

    Every refusal raises AttachmentError naming the URL and the reason; nothing
    here can silently fall back to trusting the client. Fetches are bounded:
    (5s connect, 10s read) per hop, at most three redirects, 150k bytes."""
    url = str(url or "").strip()
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https"):
        raise AttachmentError(
            f"only http(s) URLs can be fetched because a pasted URL must not read local files (got {parts.scheme or 'no'} scheme): {url[:120]}"
        )
    hops = 0
    while True:
        if not parts.hostname:
            raise AttachmentError(f"no host in the URL — only http(s) URLs can be fetched ({url[:120]})")
        why = _url_host_refusal(parts.hostname)
        if why:
            raise AttachmentError(
                f"{parts.hostname} is refused — {why} — the console fetches only public internet URLs ({url[:120]})"
            )
        try:
            response = _URL_FETCH_SESSION.get(
                url,
                allow_redirects=False,
                stream=True,
                timeout=CHAT_URL_TIMEOUT,
                headers={"User-Agent": CHAT_URL_USER_AGENT},
            )
        except Exception as error:  # noqa: BLE001 — a failed fetch is a sentence, not a traceback
            raise AttachmentError(
                f"fetching {url[:120]} failed ({type(error).__name__}: {str(error)[:120]})"
            ) from error
        why = _url_peer_refusal(response)
        if why:
            raise AttachmentError(
                f"{parts.hostname} connected into a refused range — {why} — refusing the content ({url[:120]})"
            )
        if response.status_code in (301, 302, 303, 307, 308):
            hops += 1
            if hops > CHAT_URL_MAX_REDIRECTS:
                raise AttachmentError(
                    f"{url[:120]} redirected more than {CHAT_URL_MAX_REDIRECTS} times — refusing to follow further"
                )
            location = str(response.headers.get("Location") or "").strip()
            if not location:
                raise AttachmentError(f"{url[:120]} redirected without a Location header — refusing")
            next_url = urllib.parse.urljoin(url, location)
            if urllib.parse.urlparse(next_url).scheme not in ("http", "https"):
                raise AttachmentError(
                    f"{url[:120]} redirects to a non-http(s) location — refusing to follow"
                )
            url = next_url
            parts = urllib.parse.urlparse(url)
            continue
        break
    if response.status_code != 200:
        raise AttachmentError(f"{url[:120]} answered HTTP {response.status_code} — nothing to attach")
    media = str(response.headers.get("Content-Type") or "")
    content_type = media.split(";")[0].strip().lower()
    why = _url_content_refusal(content_type)
    if why:
        raise AttachmentError(
            f"{url[:120]} serves {why} — I can only carry raster images (png, jpeg, webp, gif, bmp) and text"
        )
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        body.extend(chunk)
        if len(body) > CHAT_URL_BODY_MAX_BYTES:
            raise AttachmentError(
                f"the content at {url[:120]} is larger than the {CHAT_URL_BODY_MAX_BYTES:,}-byte fetch cap — refusing to inline it"
            )
    with contextlib.suppress(Exception):
        response.close()
    if not body:
        raise AttachmentError(f"{url[:120]} answered no content — nothing to attach")
    name = urllib.parse.unquote(parts.path.rstrip("/").rsplit("/", 1)[-1] or "")
    if content_type in CHAT_IMAGE_TYPES:
        return {
            "kind": "image",
            "mediaType": content_type,
            "data": base64.b64encode(bytes(body)).decode("ascii"),
            "name": name or "image",
        }
    charset = "utf-8"
    with contextlib.suppress(Exception):
        match = re.search(r"charset=([\w.-]+)", media, re.I)
        if match:
            codecs.lookup(match.group(1))
            charset = match.group(1)
    return {"kind": "text", "value": bytes(body).decode(charset, errors="replace"), "name": name or "page.txt"}


def _image_value(value: str) -> tuple[str, str] | None:
    """(media type, base64 data) for an image attachment's value, or None when it is not
    a base64 data URL of an allowed raster type."""
    match = _DATA_URL.match(str(value or "").strip())
    if not match:
        return None
    media, data = match.group(1).lower(), match.group(2).strip()
    if media not in CHAT_IMAGE_TYPES or not data:
        return None
    try:
        base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    return media, data


def validate_attachments(raw) -> list[dict]:
    """The attachments field of a message, checked and normalised — NEVER trusting the client.

    Each item is ``{kind: image|text|url|path, value, name?}`` (the console's ConsoleMessageInput
    shape). Returns clean items (image: mediaType + data resolved from its data URL; url: the
    URL FETCHED SERVER-SIDE and converted into the image or text item it serves — the browser
    is never trusted to inline arbitrary content); raises AttachmentError with a sentence the
    chat can show for anything over a cap, malformed, or refusing the SSRF gate. A missing or
    non-list field is no attachments at all."""
    if not isinstance(raw, list) or not raw:
        return []
    if len(raw) > CHAT_ATTACHMENT_MAX:
        raise AttachmentError(f"at most {CHAT_ATTACHMENT_MAX} attachments ride one message (sent {len(raw)})")
    clean: list[dict] = []
    total = 0
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise AttachmentError(f"attachment {index} is not an object")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ("image", "text", "url", "path"):
            raise AttachmentError(f"attachment {index}: kind must be image, text, url or path so it has a handler (got {kind or 'none'!r})")
        value = item.get("value")
        if not isinstance(value, str) or not value.strip():
            raise AttachmentError(f"attachment {index}: empty value")
        if len(value) > CHAT_ATTACHMENT_ITEM_CAP:
            raise AttachmentError(
                f"attachment {index} is too large ({len(value):,} characters; the cap is {CHAT_ATTACHMENT_ITEM_CAP:,})"
            )
        name = str(item.get("name") or "").strip()[:200]
        fetched: dict | None = None
        if kind == "url":
            # THE SERVER FETCHES IT, not the browser: the SSRF gate runs first, and
            # what comes back rides as the image/text item it serves. The URL string
            # itself is not the attachment — its content is what counts the caps.
            fetched = _fetch_url_attachment(value)
            fetched["name"] = name or fetched.get("name") or "url"
            value = fetched.get("data") or fetched.get("value") or ""
            if len(value) > CHAT_ATTACHMENT_ITEM_CAP:
                raise AttachmentError(
                    f"attachment {index} is too large ({len(value):,} characters; the cap is {CHAT_ATTACHMENT_ITEM_CAP:,})"
                )
        total += len(value)
        if total > CHAT_ATTACHMENT_TOTAL_CAP:
            raise AttachmentError(
                f"the attachments are too large together (the cap is {CHAT_ATTACHMENT_TOTAL_CAP:,} characters)"
            )
        if fetched is not None:
            clean.append(fetched)
            continue
        if kind == "image":
            image = _image_value(value)
            if image is None:
                raise AttachmentError(
                    f"attachment {index}: image must be a base64 data URL because the model decodes the bytes: "
                    + ", ".join(t.split("/", 1)[1] for t in CHAT_IMAGE_TYPES)
                )
            clean.append({"kind": "image", "mediaType": image[0], "data": image[1], "name": name})
        else:
            clean.append({"kind": kind, "value": value, "name": name})
    return clean


def _attachment_blocks(attachments: list[dict]) -> list[dict]:
    """One user message's content blocks for its attachments: an image rides as an image
    block (the console's own read-back shape, {type, mediaType, data, name}); a text or
    path file rides as a labeled text block so the model knows what it is reading."""
    blocks: list[dict] = []
    for item in attachments:
        if item.get("kind") == "image":
            blocks.append({"type": "image", "mediaType": item["mediaType"], "data": item["data"],
                           "name": item.get("name") or "image"})
        elif item.get("kind") == "image-note":
            blocks.append({"type": "text", "text": f"[an image was attached earlier: {item.get('name') or 'image'} — its picture was read in that turn]"})
        elif item.get("kind") == "image-blocked":
            # A model that cannot read pictures gets the labeled note instead of
            # megabytes it would choke on — the call carries what it CAN read.
            blocks.append({"type": "text", "text": f"[an image was attached: {item.get('name') or 'image'}]"})
        else:
            label = item.get("name") or ("file" if item.get("kind") == "text" else "path")
            what = "file" if item.get("kind") == "text" else "file at path"
            blocks.append({"type": "text", "text": f"[attached {what}: {label}]\n{item.get('value') or ''}"})
    return blocks


def _as_the_model_sees_them(files: list[dict] | None, reads_images: bool) -> tuple[list[dict], list[str]]:
    """The turn's attachments as this model may receive them. When the model cannot
    read pictures, every image degrades to its labeled note instead of failing the
    call at the endpoint. Returns (files to send, names of the images dropped)."""
    if not files or reads_images:
        return files or [], []
    dropped = [str(item.get("name") or "image") for item in files if item.get("kind") == "image"]
    if not dropped:
        return files, []
    seen = [
        {"kind": "image-blocked", "name": item.get("name") or "image"}
        if item.get("kind") == "image"
        else item
        for item in files
    ]
    return seen, dropped


def user_message(text: str, attachments: list[dict] | None = None) -> dict:
    """The user turn for the model: plain text when nothing is attached (the shape every
    earlier caller already sends), else the text block followed by each attachment's block."""
    if not attachments:
        return {"role": "user", "content": text}
    blocks = [{"type": "text", "text": text}] if text else []
    return {"role": "user", "content": blocks + _attachment_blocks(attachments)}


def parse_step(response: str) -> dict:
    """One model reply → {thought, reply, action, tool_name, tool_args, tool_calls}.

    ``tool_calls`` is the SEVERAL-calls shape (UPLOADS-BOXES-PLAN phase 2):
    ``[{"tool_name", "tool_args"}, ...]`` when the decision named more than one
    call, else empty. A one-call decision keeps the classic single fields, so
    every caller that never asked for several reads exactly what it always did."""
    text = str(response or "").strip()
    step = {"thought": "", "reply": text, "action": "done", "tool_name": "", "tool_args": {}, "tool_calls": []}
    obj = _decision_object(text)
    if obj is None:
        return step
    thought = str(obj.get("thought") or obj.get("reasoning") or "").strip()
    reply = str(obj.get("reply") or obj.get("message") or obj.get("answer") or obj.get("content") or "").strip()
    tool = str(obj.get("tool_name") or obj.get("tool") or "").strip()
    action = str(obj.get("action") or "").strip().lower()
    if action not in ("use_tool", "use tool", "tool", "call_tool", "run_tool"):
        action = "done"
    calls: list[dict] = []
    for entry in obj.get("tool_calls") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("tool_name") or entry.get("tool") or entry.get("name") or "").strip()
        if name:
            calls.append({"tool_name": name, "tool_args": _mapping(entry.get("tool_args"), entry.get("args"), entry.get("arguments"))})
    if calls:
        tool = tool or calls[0]["tool_name"]
    return {
        "thought": thought,
        "reply": reply,
        "action": (action if tool else "done") if action == "use_tool" else action,
        "tool_name": tool,
        "tool_args": _mapping(obj.get("tool_args"), obj.get("args"), obj.get("arguments")),
        "tool_calls": calls,
    }


# ── the model's view of the thread ──────────────────────────────────────────────────────────


def _replayed_attachments(raw) -> list[dict]:
    """A journaled user.message's attachments for history: text/path files as they were
    recorded; an image only as its name (its bytes were read when it was sent)."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "image":
            out.append({"kind": "image-note", "name": str(item.get("name") or "image")})
        elif item.get("kind") in ("text", "path") and isinstance(item.get("value"), str):
            out.append({"kind": item["kind"], "value": item["value"], "name": str(item.get("name") or "")})
    return out


def history_from_records(records: list[dict], max_turns: int = CHAT_HISTORY_TURNS) -> list[dict]:
    """Earlier turns as model messages, newest ``max_turns`` exchanges, starting at a user message.

    Thoughts are not replayed — they were reasoning, not the conversation."""
    starts = [index for index, record in enumerate(records) if record.get("kind") == "user.message"]
    if not starts:
        return []
    messages: list[dict] = []
    for record in records[starts[max(0, len(starts) - max_turns)] :]:
        kind = record.get("kind")
        if kind == "user.message":
            # A message's attachments replay with it (the journal kept them), except image
            # bytes: an image was read in the turn it was sent, and replaying megabytes of
            # base64 into every later turn would burn the context window for no new reading.
            messages.append(user_message(str(record.get("content") or ""), _replayed_attachments(record.get("attachments"))))
        elif kind == "assistant.message":
            if str(record.get("phase") or "") == "error":
                continue  # a blocked note is state, not something the model said (2026-11-30)
            content = str(record.get("content") or "")
            if content:
                messages.append({"role": "assistant", "content": content})
        elif kind == "tool.call":
            messages.append(
                {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "action": "use_tool",
                            "tool_name": str(record.get("name") or "tool"),
                            "tool_args": record.get("args") or {},
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        elif kind == "tool.result":
            messages.append(
                {"role": "user", "content": "RESULT: " + str(record.get("output") or "")[:CHAT_TOOL_RESULT_CAP]}
            )
    return messages


# ── one turn ────────────────────────────────────────────────────────────────────────────────

_STEP_CAP_NOTE = (
    "I hit this turn's tool limit before I could finish. Say \"continue\" and I'll pick up where I stopped."
)


def _response_problem(response) -> str | None:
    if not isinstance(response, str):
        return f"the model returned {type(response).__name__} instead of text"
    text = response.strip()
    if not text or text == "(empty response)":
        return "empty"
    if text.startswith("Error:"):
        return f"the model returned an error ({text[:200]})"
    return None


def _stamp_now() -> str:
    """The reasoning span's wall-clock stamp, the journal's own format (ms precision —
    second-precision stamps would round a real 2.4s down and a short thought to 0.0s).
    Delegates to the one platform stamp (rule 4)."""
    from suijin.server.platform.lib.swallow import now_iso

    return now_iso(ms=True)


def _model_step(generate_step: Callable, messages: list[dict], emit_delta: Callable, on_retry: Callable | None = None, cancelled: Callable | None = None) -> tuple[object, str, dict]:
    """One model call. Live reasoning pieces are streamed to the operator as they arrive.

    KEEP ASKING UNTIL IT WORKS (operator 2026-12-06): a provider failure retries — 5 seconds
    between the first three attempts, 10 seconds after, forever — and every attempt is
    announced through ``on_retry(attempt, delay, error)`` so the error card shows the count.
    The wait is sliced so Stop/Delete land mid-wait.

    Returns ``(response, streamed, stamps)``: ``started``/``ended`` are the reasoning's real
    wall-clock span (first delta → last delta) so the journal can carry a genuine "Thought
    for Xs"; both are None when nothing streamed."""
    pieces: list[str] = []
    stamps: dict = {"started": None, "ended": None}

    def on_delta(kind, text):
        if kind == "reasoning" and text:
            pieces.append(str(text))
            now = _stamp_now()
            if stamps["started"] is None:
                stamps["started"] = now
            stamps["ended"] = now
            with contextlib.suppress(Exception):
                emit_delta("reasoning", str(text))

    attempt = 0
    # QUOTA DEATH IS LOUD, NOT SILENT (field 2026-12-08, "it just died. didn't do any
    # work"): a provider rate limit (Z.ai 1302) retried forever hung the turn silently.
    # Rate-limit failures are announced with the reason, and after 8 straight ones the
    # turn ends with a clear error — the quota resets on its own; retrying for hours
    # helps nobody.
    while True:

        try:
            response = generate_step(messages, on_delta)
            return response, "".join(pieces).strip(), stamps
        except Exception as error:  # noqa: BLE001 — retried per the operator's cadence, never a crash
            attempt += 1
            is_rate_limit = "1302" in str(error) or "rate limit" in str(error).lower()
            # CADENCE (operator 2026-12-08): attempt 1 → 5s, 2–9 → 10s, 10+ → 30s
            delay = 5.0 if attempt == 1 else 10.0 if attempt < 10 else 30.0
            # 429 NEVER ENDS THE TURN (operator 2026-12-08): the error shows, the retry
            # continues on the same cadence — the quota resets on its own.
            announce = RuntimeError(
                f"provider rate-limited (plan quota) — attempt {attempt}, retrying in {delay:.0f}s"
            ) if is_rate_limit else error
            if on_retry is not None:
                with contextlib.suppress(Exception):
                    on_retry(attempt, delay, announce)
            for _ in range(max(1, int(delay / 0.5))):
                if cancelled is not None and cancelled():
                    return f"Error: {type(error).__name__}: {error}", "".join(pieces).strip(), stamps
                time.sleep(0.5)


def _run_tool_calls(calls, *, run_tool, record, steps, after_tool) -> dict | None:
    """Run one iteration's tool calls in order; each entry gains ``_result``.

    Housekeeping calls (the manifest field, never a name list) run together and
    stay OUT of the transcript: their call and result are journaled as one
    ``tool.journal`` record for audit. A normal call renders as it always did,
    and a FAILING housekeeping call renders its error like any other failure.
    Returns the turn-ending result dict when a call ended the turn, else None.
    """
    from suijin.server.tools.lib import tool_ids

    minter = tool_ids.Minter()  # one per iteration: name first, -2/-3 on repeats
    for entry in calls:
        name, args = entry["tool_name"], entry["tool_args"]
        call_id = minter.mint(name)
        housekeeping = is_housekeeping(name)
        if not housekeeping:
            record("tool.call", id=call_id, name=name, args=args)
        failed = False
        try:
            result = run_tool(name, args)
            # STOP WORK / OPERATOR QUESTION (operator 2026-12-09): the tool itself says
            # the closing line (or asks the operator's question) and ends the turn.
            if isinstance(result, dict) and result.get("__end_turn__"):
                end_record = result.get("record") or {}
                record("assistant.message", content=str(end_record.get("content") or ""), phase="final")
                state = "stopped_by_agent" if result.get("state") == "stopped_by_agent" else "question"
                entry["_result"] = ""
                return {"state": state, "reply": str(end_record.get("content") or ""), "steps": steps + 1,
                        "note": "", "capped": False}
            result_text = result if isinstance(result, str) else json.dumps(result, default=str, ensure_ascii=False)
        except Exception as error:  # noqa: BLE001 — a tool error feeds back to the model
            failed = True
            result_text = f"Error: {type(error).__name__}: {error}"
        entry["_result"] = result_text
        if housekeeping and not failed:
            record("tool.journal", id=call_id, name=name, args=args, output=result_text[:CHAT_RECORD_CAP])
        else:
            record("tool.result", id=call_id, name=name, output=result_text[:CHAT_RECORD_CAP],
                   **({"failed": True} if failed else {}))
        if after_tool is not None:
            after_tool()
    return None


def _record_thought(thought: str, streamed: str, record: Callable, stamps: dict | None = None) -> None:
    """The reasoning the operator sees is what streamed live, else the JSON thought — delivered
    ONCE, by its record: the record is rung the moment it is written, so a thought that did not
    stream must not also be sent as a delta or the operator would read it twice. ``stamps``
    (started/ended, from the stream) ride the record so the reloaded transcript shows the REAL
    thinking span instead of guessing one."""
    content = streamed or str(thought or "").strip()
    if content:
        record("assistant.reasoning", content=content, started=(stamps or {}).get("started"), ended=(stamps or {}).get("ended"))


def run_turn(
    user_text: str,
    *,
    attachments: list[dict] | None = None,
    history: list[dict],
    system_prompt: str,
    generate_step: Callable,
    run_tool: Callable,
    emit_delta: Callable,
    record: Callable,
    paused: Callable | None = None,
    max_tool_rounds: int = 16,
    cancelled: Callable[[], bool] | None = None,
    after_tool: Callable[[], None] | None = None,
    pending: Callable[[], str | dict | None] | None = None,
    max_steps: int = CHAT_MAX_STEPS,
    supports_images: Callable[[], bool] | None = None,
    notifications: Callable[[], list[dict]] | None = None,
) -> dict:
    """Run one conversation turn for ``user_text``.

    ``attachments`` are the message's already-validated attachments (validate_attachments);
    they ride the user message as blocks, so the model actually receives them.

    ``supports_images()`` says whether this turn's model reads pictures (the config's
    ``vision`` override, else the catalog). When it says no, every image degrades to its
    labeled note — the call carries what the model CAN read instead of failing at the
    endpoint — and the operator is told ONCE, here in the reply path, that the picture was
    not read. None (the default) sends blocks unchanged, exactly as callers always did.

    ``pending()`` is asked before every step after the first: when it returns text, the operator
    sent a message while the turn was working, and the model reads it before going on.

    Returns ``{state, reply, steps, note, capped}`` with state ``done`` | ``cancelled`` | ``error``.
    """
    cancelled = cancelled or (lambda: False)
    # asked lazily, at most once per turn — and only when pictures actually ride
    _reads_images: bool | None = None

    def reads_images() -> bool:
        nonlocal _reads_images
        if _reads_images is None:
            try:
                _reads_images = bool(supports_images()) if supports_images is not None else True
            except Exception:  # noqa: BLE001 — a broken vision probe degrades, never fails the turn
                _reads_images = False
        return _reads_images

    said_unread_images = False

    def note_unread_images(dropped: list[str]) -> None:
        nonlocal said_unread_images
        if not dropped or said_unread_images:
            return
        said_unread_images = True
        names = ", ".join(dropped)
        pronoun = "it" if len(dropped) == 1 else "them"
        verb = "was" if len(dropped) == 1 else "were"
        record(
            "assistant.message",
            phase="say",
            content=f"I can't read images with this model — {names} {verb} attached, but I couldn't see {pronoun}.",
        )

    turn_files, dropped = _as_the_model_sees_them(attachments, reads_images() if attachments else True)
    note_unread_images(dropped)
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        *history,
        user_message(user_text, turn_files),
    ]
    if notifications is not None:
        # THE BACKEND NOTIFICATIONS (UPLOADS-BOXES-PLAN phases 1 + 3): operator
        # uploads and mesh messages/DMs, one block each in the next turn's
        # context — the same notification class as mesh wakes, never UI chrome.
        # Each take() returns its notes once.
        with contextlib.suppress(Exception):
            for note in notifications() or []:
                if isinstance(note, dict) and note.get("text"):
                    messages.append({"role": "user", "content": str(note["text"])})
    steps = 0
    # PAUSE HOLDS AT THE ROUND BOUNDARY (operator 2026-12-09): the messages accumulated
    # so far are the state; the same conversation continues on unpause. Nothing is
    # discarded — pause only delays the next model round.
    while paused is not None and paused():
        if cancelled():
            return {"state": "cancelled", "reply": "", "steps": steps, "note": "paused", "capped": False}
        time.sleep(0.5)
    empties = 0
    transport_retries = 0
    nudges = 0
    rounds_left = max_steps
    while rounds_left > 0:
        if cancelled():
            return {"state": "cancelled", "reply": "", "steps": steps, "note": "cancelled", "capped": False}
        if steps and pending is not None:
            extra = pending()
            if extra:
                # A queued message may carry attachments: {text, attachments} or plain text.
                extra_text = str(extra.get("text") or "") if isinstance(extra, dict) else str(extra)
                extra_files = extra.get("attachments") if isinstance(extra, dict) else None
                seen_files, dropped_extra = _as_the_model_sees_them(extra_files, reads_images() if extra_files else True)
                note_unread_images(dropped_extra)
                blocks = [{"type": "text", "text": f"The operator sent this while you were working: {extra_text}"}]
                blocks += _attachment_blocks(seen_files or [])
                messages.append({"role": "user", "content": blocks if extra_files else blocks[0]["text"]})
        response, streamed, stamps = _model_step(
            generate_step, messages, emit_delta,
            on_retry=lambda attempt, delay, error: record(
                "assistant.message",
                phase="error",
                retry=True,
                content=f"attempt {attempt} failed — retrying in {delay:.0f}s ({type(error).__name__}: {str(error)[:140]})",
            ),
            cancelled=cancelled,
        )
        problem = _response_problem(response)
        # A reasoning model that never emits content hands its reasoning back AS the response
        # (see providers generate): that is a missing answer, not one — and it already streamed.
        if problem is None and streamed and isinstance(response, str) and response.strip() == streamed:
            problem = "reasoning-only"
        verdict = providers_classify(text=response) if isinstance(response, str) else None
        if problem == "reasoning-only" and nudges < 1:
            rounds_left -= 1
            nudges += 1
            messages += [
                {"role": "assistant", "content": response},
                {
                    "role": "user",
                    "content": "That was only your reasoning — reply with the JSON object itself, because the turn cannot continue without it. Now answer the operator: "
                    "reply with the JSON object (thought, reply, action).",
                },
            ]
            continue
        if problem == "reasoning-only":
            problem = "the model returned reasoning but no answer"
        if problem == "empty" and empties < CHAT_EMPTY_RETRIES:
            rounds_left -= 1
            empties += 1
            messages += [
                {"role": "assistant", "content": ""},
                {"role": "user", "content": "Your last reply was empty. Answer the operator now."},
            ]
            continue
        if problem:
            # THE BOUNDED CADENCE (operator 2026-12-13): rate-limit/overload/transport
            # failures retry on the operator's bands — 5s×3, 10s×7, 30s from 11, stop at
            # 100 — announcing every wait; UNKNOWN retries 3 attempts. Hard config errors
            # (bad key, no credit, unknown model) never loop. A retry is NOT a tool round:
            # it does not consume max_steps (the 100-attempt cap must stay reachable).
            # The card below is the provider's string verbatim.
            if verdict is not None and verdict.retryable:
                cap = providers_class_caps.get(verdict.klass, providers_retry_cap)
                if transport_retries + 1 < cap:  # the bound counts TOTAL attempts, first call included
                    transport_retries += 1
                    delay = providers_retry_delay(transport_retries)
                    record(
                        "assistant.message",
                        phase="error",
                        retry=True,
                        content=f"attempt {transport_retries} failed — retrying in {delay:.0f}s ({str(response)[7:170]})",
                    )
                    for _ in range(max(1, int(delay / 0.5))):
                        if cancelled():
                            return {"state": "error", "reply": "", "steps": steps, "note": "cancelled", "capped": False}
                        time.sleep(0.5)
                    continue
            note = (
                f"the model returned an empty reply {CHAT_EMPTY_RETRIES + 1} times" if problem == "empty" else problem
            )
            if isinstance(response, str) and response.strip().startswith("Error:"):
                # THE OPERATOR READS THE RAW ERROR (2026-12-13): a provider failure's card is
                # exactly the provider's string — no wrapper, no advice. The empty-reply case
                # keeps its own honest message (there is no provider error to show).
                record("assistant.message", content=response, phase="error")
            else:
                record("assistant.message", content=f"I couldn't answer that one: {note}. Send it again.", phase="error")
            return {"state": "error", "reply": "", "steps": steps, "note": note, "capped": False}
        rounds_left -= 1
        empties = 0
        step = parse_step(response)
        steps += 1
        _record_thought(step["thought"], streamed, record, stamps)
        use_tool = step["action"] == "use_tool" and bool(step["tool_name"])
        if steps >= max_tool_rounds:
            record("assistant.message", content=f"Stopping here \u2014 this turn hit the {max_tool_rounds}-round tool limit. Send a message to continue.", phase="error")
            return {"state": "error", "reply": "", "steps": steps, "note": f"tool-round cap ({max_tool_rounds})", "capped": True}
        if step["reply"]:
            record("assistant.message", content=step["reply"], phase="step" if use_tool else "final")
        if not use_tool:
            return {
                "state": "done",
                "reply": step["reply"] or step["thought"] or _STEP_CAP_NOTE,
                "steps": steps,
                "note": "",
                "capped": False,
            }
        # SEVERAL CALLS IN ONE ITERATION (UPLOADS-BOXES-PLAN phase 2): a decision may
        # name a list of calls. Housekeeping calls run together and stay OUT of the
        # transcript (journaled for audit); a normal call renders as always; a
        # FAILING housekeeping call renders its error like any other failure.
        calls = step["tool_calls"] or [{"tool_name": step["tool_name"], "tool_args": step["tool_args"]}]
        results: list[str] = []
        ended = _run_tool_calls(calls, run_tool=run_tool, record=record, steps=steps, after_tool=after_tool)
        if ended is not None:
            return ended
        for entry in calls:
            results.append(entry["_result"])
        messages += [
            {"role": "assistant", "content": response},
            {"role": "user", "content": "\n".join(
                f"RESULT ({entry['tool_name']}): {entry['_result'][:CHAT_TOOL_RESULT_CAP]}" for entry in calls
            ) if len(calls) > 1 else f"RESULT: {results[0][:CHAT_TOOL_RESULT_CAP]}"},
        ]

    # Step cap: one more call for a wrap-up, and whatever it says is the final answer.
    if cancelled():
        return {"state": "cancelled", "reply": "", "steps": steps, "note": "cancelled", "capped": True}
    messages.append(
        {
            "role": "user",
            "content": (
                f"STEP LIMIT: you have used all {max_steps} tool steps for this turn. Answer the operator now "
                'with your best reply so far — action "done", no more tools.'
            ),
        }
    )
    response, streamed, stamps = _model_step(
        generate_step, messages, emit_delta,
        on_retry=lambda attempt, delay, error: record(
            "assistant.message",
            phase="error",
            retry=True,
            content=f"attempt {attempt} failed — retrying in {delay:.0f}s ({type(error).__name__}: {str(error)[:140]})",
        ),
        cancelled=cancelled,
    )
    note = f"hit the {max_steps}-step tool limit"
    if _response_problem(response):
        record("assistant.message", content=_STEP_CAP_NOTE, phase="final")
        return {"state": "done", "reply": _STEP_CAP_NOTE, "steps": steps, "note": note, "capped": True}
    step = parse_step(response)
    steps += 1
    _record_thought(step["thought"], streamed, record, stamps)
    reply = step["reply"] or step["thought"] or _STEP_CAP_NOTE
    record("assistant.message", content=reply, phase="final")
    return {"state": "done", "reply": reply, "steps": steps, "note": note, "capped": True}
