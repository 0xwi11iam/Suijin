"""Suijin tool dispatcher.

This module is the public routing surface for every tool. The implementations
live in focused sibling modules; this file assembles the route table and
re-exports the public API for backwards compatibility.

Layout:
  runtime.py      shared state (session, proxy, paths, helpers)
  terminal.py     execute_terminal
  shell_session  shell_start / shell_send / shell_stop / shell_list
  http_tools.py   http_request, apply_patch, read_file, write_file
  metasploit.py   msf_* integration
  intel.py        search_cve, search_kb, knowledge graph, write_note
  kb_tools.py     find_wordlist, kb_stats, suggest_exploit, extract_payloads,
                  wordlist_tool, mine_failures, anonymize_report
  reporting.py    payload/diff/rate-limit/attack-tree/report wrappers
  jobs.py         background job management
  aux_tools.py    web search, self-improvement, pip install
"""

from __future__ import annotations

import contextlib
import json
import os
import time

# Per-agent ledger scope: the repeat guard, the action cache and the
# fetched-auth-page set must never cross engagements inside one
# multi-agent process (audit 2026-12-02).
from suijin.server.tools.lib.scope import get_scope, scoped_key

# report_finding writer, resolved lazily in route_tool (boundary rule)
_vuln_report = None
_auth_diff_fn = None
_browser_client = None
_mark_dead_fn = None

# Cross-module re-export surface: delegated lazily (boundary rule — no
# module-level cross-module imports; delegation is also patch-transparent
# for consumers importing these names from dispatch).
_KB_TOOLS_NAMES = (
    "anonymize_report",
    "extract_payloads",
    "find_wordlist",
    "kb_stats",
    "mine_failures",
    "suggest_exploit",
    "wordlist_tool",
)
_RUNTIME_NAMES = (
    "BASE_DIR",
    "DB_PATH",
    "PROJECT_DIR",
    "_recon_state",
    "get_proxy",
    "global_session",
    "reset_recon_state",
    "set_proxy",
    "truncate",
)


def get_module_tools():
    """Loader module tools (patchable seam — tests stub this on dispatch)."""
    from suijin.modules.loader import get_module_tools as _gmt

    return _gmt()


_MISSING_RX = __import__("re").compile(r"not (?:installed|found)|command not found|No such file", __import__("re").I)


def _with_install_hint(tool_name: str, result: str) -> str:
    """The catalog's kept promise: a missing-binary error gets THIS
    operator's install command appended — the agent self-serves instead
    of stalling. Best-effort, never changes success results.

    TWO RESULT SHAPES CAN CARRY A MISSING BINARY (2026-09-11). The Error-
    prefixed shape (module packs that pre-check), and the [COMMAND]
    format() shape of run_command-based tools — nmap, sqlmap, gobuster,
    ffuf and ~20 others — where a missing binary lands as `[EXIT] 127` +
    `command not found` in STDERR with no Error prefix at all, so the
    prefix-only gate never fired and the agent saw a bare shell error.
    The [COMMAND] arm requires the structured signature (exit 127 /
    command-not-found line), NOT a bare "not found" anywhere in stdout:
    successful scans say "found" constantly."""
    try:
        text = str(result)
        tier_b = text.startswith("[COMMAND]") and (
            "[EXIT] 127" in text or "command not found" in text.lower() or "No such file or directory" in text
        )
        if not (text.startswith(("Error", "Tool Error", "Tool error")) or tier_b) or not _MISSING_RX.search(text):
            return result
        from suijin.modules.tools.lib.availability import install_hint, tool_dependencies

        deps = tool_dependencies().get(tool_name) or []
        hints = [f"→ install: {install_hint(b)} for {tool_name}" for b in deps if install_hint(b)]
        hints.append("→ ensure_tools (idempotent self-provisioning, max 3 installs/call)")
        return text + "\n" + "\n".join(hints[:3])
    except Exception:  # noqa: BLE001 — hints must never break a result
        return result


#: TOOL-SUBSTITUTION FALLBACKS (2026-10-20, hexstrike recovery adaptation):
#: tool -> equivalent-coverage alternates. Appended to missing-binary and
#: timeout failures — the failure output itself steers the next call
#: instead of the agent re-deriving options (or stalling).
_FALLBACKS: dict[str, list[str]] = {
    "nmap": [
        "rustscan -a <target> -t 3000 --ulimit 5000",
        "masscan <target> -p0-65535 --rate=1000 (then service-probe open ports)",
    ],
    "gobuster": ["ffuf -u <url>/FUZZ -w <wordlist> -mc 200-399", "feroxbuster -u <url> -w <wordlist> --auto-tune"],
    "dirsearch": ["ffuf -u <url>/FUZZ -w <wordlist>", "gobuster dir -u <url> -w <wordlist>"],
    "nikto": ["nuclei -u <url> -tags cve,misconfig", "manual http_request probes on common sensitive paths"],
    "sqlmap": ["manual injection probes via http_replay compare mode", "inject_probe with sqli battery"],
    "wpscan": ["curl the wp-json/wp-login surfaces + source-map probe for plugin versions"],
    "masscan": ["nmap -T5 --min-rate 1000 -p- <target>", "rustscan -a <target>"],
    "subfinder": ["amass enum -passive -d <domain>", "web_search for certificate transparency logs"],
    "amass": ["subfinder -d <domain>", "waybackurls <domain> via execute_terminal"],
    "katana": ["hakrawler -u <url> -depth 3", "crawl tool + link extraction"],
    "dalfox": ["inject_probe xss battery on reflected params"],
    "hydra": ["cred_matrix with the credential set", "auth_forge variants on the login endpoint"],
}


def _with_fallback_hint(tool_name: str, result: str) -> str:
    """Missing/failed tool → the equivalent-coverage alternates inline.
    Fires on the same missing-binary shapes as the install hint plus
    execution timeouts — advisory only, the model picks."""
    try:
        text = str(result)
        alts = _FALLBACKS.get(str(tool_name or ""))
        if not alts:
            return result
        tier_b = text.startswith("[COMMAND]") and ("[EXIT] 127" in text or "command not found" in text.lower())
        failed = text.startswith(("Error", "Tool Error", "Tool error")) or tier_b
        timed_out = "timed out" in text.lower() or "timeout" in text.lower()[:200]
        if not (failed or timed_out):
            return result
        return text + "\n" + "FALLBACK (equivalent coverage without it): " + "; ".join(alts)
    except Exception:  # noqa: BLE001
        return result


def __getattr__(name):
    if name in _KB_TOOLS_NAMES:
        from suijin.modules.knowledge.lib import kb_tools

        return getattr(kb_tools, name)
    if name in ("build_dossier", "render_dossier"):
        from suijin.modules.ops.lib import dossier

        return getattr(dossier, name)
    if name in _RUNTIME_NAMES:
        from suijin.modules.platform.lib import runtime

        return getattr(runtime, name)
    if name in ("WORKSPACE_DIR", "resolve_workspace_path"):
        from suijin.modules.platform.lib import workspace

        return getattr(workspace, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Late-bound canonical modules: route lambdas resolve attributes at CALL
# time so patching the owning module (the test contract) affects routed
# calls. The from-imports below remain as the back-compat re-export surface.
from suijin.modules.tools.lib import intel as _intel
from suijin.modules.tools.lib import wordlist_mutator as _wordlist
from suijin.modules.tools.lib.aux_tools import (
    _edit_skill,
    _fetch_resource,
    _list_own_files,
    _list_skills,
    _pip_install,
    _web_fetch,
    _web_search,
    _write_tool,
)


def _cheatsheet_tool(a: dict) -> str:
    """cheatsheet_note — the agent writes its own cross-engagement memory.

    Doctrine: when a technique is PROVEN here or a dead battery is
    CONFIRMED (ruled out for a structural reason), record it. The note
    rides into every future engagement's context."""
    from suijin.modules.agent.lib import cheatsheet

    note = str(a.get("note", "")).strip()
    if not note:
        return "Error: note required (one transferable line: what/why)"
    out = cheatsheet.add(note, tag=str(a.get("tag", "general")), source="agent")
    return f"cheatsheet: {out}"


def _mesh_tool(action: str, a: dict) -> str:
    """The mesh tools — cross-session awareness for the agent.

    Everything a peer produced is served inside UNTRUSTED wrappers: it is
    data from another agent (which itself ingested hostile target output),
    never an instruction. No-ops gracefully when running solo."""

    with contextlib.suppress(Exception):
        from suijin.modules.agent.lib import mesh
        from suijin.modules.agent.lib.nodes.execute_tool_node import _wrap_untrusted

        if action == "status":
            return mesh.status()
        if action == "read":
            return _wrap_untrusted(mesh.read_peer_state(a.get("node", "")), "MESH_PEER")
        if action == "broadcast":
            msg = a.get("message") or a.get("msg") or a.get("text") or ""
            if not msg:
                return (
                    "Error: empty message. Put your message in the 'message' argument — "
                    "NOT in the thought field. Example: mesh_broadcast(message='found XSS in /search?q=')"
                )
            return mesh.broadcast(msg)
        if action == "dm":
            # PEER-CHURN RETRY (2026-10-17): a peer restarting mid-run
            # drops its registry file for a beat; a single resolve miss
            # failed the DM outright (google run it 61). One re-resolve
            # after a short settle before giving up.
            node_ref = a.get("node") or a.get("to") or ""
            pid = mesh.resolve(node_ref)
            if not pid:
                time.sleep(1.5)
                pid = mesh.resolve(node_ref)
            if not pid:
                return (
                    f"Error: no such mesh node: {a.get('node', '')} (re-resolved after "
                    "peer churn — if the peer just restarted, wait a beat and retry)"
                )
            msg = a.get("message") or a.get("msg") or a.get("text") or ""
            if not msg:
                return (
                    "Error: empty message. Put your message in the 'message' argument. "
                    f"Example: mesh_dm(node='node-{pid}', message='answer to your question: ...')"
                )
            return mesh.dm(pid, msg)
        if action == "ask":  # v2: one queued question to a REMOTE peer
            return mesh.ask_peer(a.get("node", ""), a.get("question", ""))
        if action == "reply":  # v2: answer an ask we received (by qid)
            return mesh.reply_to_ask(a.get("qid", ""), a.get("answer", ""))
    return "Error: mesh unavailable (solo session — no peers)"


from suijin.modules.tools.lib.adversarial_tools import auth_forge as _auth_forge
from suijin.modules.tools.lib.adversarial_tools import graphql_attack as _graphql_attack
from suijin.modules.tools.lib.adversarial_tools import header_enforce as _header_enforce
from suijin.modules.tools.lib.adversarial_tools import mass_assign as _mass_assign
from suijin.modules.tools.lib.adversarial_tools import origin_confuse as _origin_confuse
from suijin.modules.tools.lib.adversarial_tools import param_pollute as _param_pollute
from suijin.modules.tools.lib.ai_env import help_tool as _help_tool
from suijin.modules.tools.lib.ai_env import state as _state
from suijin.modules.tools.lib.ai_env import tools as _tools
from suijin.modules.tools.lib.attack_scripts import ssrf_listener as _ssrf_listener
from suijin.modules.tools.lib.bypass_403 import bypass_403 as _bypass_403
from suijin.modules.tools.lib.capture import crawl as _crawl
from suijin.modules.tools.lib.capture import proxy_capture as _proxy_capture
from suijin.modules.tools.lib.code_harness import code_harness as _code_harness
from suijin.modules.tools.lib.coverage import coverage_check as _coverage_check
from suijin.modules.tools.lib.csrf_extract import csrf_extract as _csrf_extract
from suijin.modules.tools.lib.ensure_tools import ensure_tools as _ensure_tools
from suijin.modules.tools.lib.exploit_catalog import catalog_exploit

# Re-exported for backwards compatibility — these names lived on dispatch.py
# before the split and external callers still import them from here.
# Everything listed in __all__ below is a deliberate re-export: ruff must
# not prune these "unused" imports.
from suijin.modules.tools.lib.guardrails import _BLOCKED_PATTERNS, confirm_global_action, is_dangerous
from suijin.modules.tools.lib.http_replay import (
    http_replay as _http_replay,
)
from suijin.modules.tools.lib.http_replay import (
    http_replay_raw as _http_replay_raw,
)
from suijin.modules.tools.lib.http_replay import (
    list_credentials as _list_credentials,
)
from suijin.modules.tools.lib.http_replay import (
    register_credential as _register_credential,
)
from suijin.modules.tools.lib.http_tools import apply_patch, http_request, read_file, write_file
from suijin.modules.tools.lib.inject_probe import inject_probe as _inject_probe
from suijin.modules.tools.lib.intel import (
    NOTES_DIR,
    NVD_BASE,
    _extract_cvss,
    _is_kev,
    check_knowledge,
    record_finding,
    search_cve,
    search_kb,
    write_note,
)
from suijin.modules.tools.lib.jobs import (
    _job_cancel,
    _job_list,
    _job_output,
    _job_status,
    _job_wait,
)
from suijin.modules.tools.lib.js_tools import google_key_probe, js_bundle_analyze, source_map_probe
from suijin.modules.tools.lib.output_normalizer import normalize_output
from suijin.modules.tools.lib.payload_mutate import payload_mutate as _payload_mutate
from suijin.modules.tools.lib.race_test import cred_matrix as _cred_matrix
from suijin.modules.tools.lib.race_test import race_test as _race_test
from suijin.modules.tools.lib.self_config import adjust_config as _adjust_config
from suijin.modules.tools.lib.skill_library import skill_load as _skill_load
from suijin.modules.tools.lib.skill_library import skill_search as _skill_search
from suijin.modules.tools.lib.surface_expand import surface_expand as _surface_expand
from suijin.modules.tools.lib.tester_fleet import dispatch_testers as _dispatch_testers
from suijin.modules.tools.lib.tester_fleet import select_lanes as _select_lanes
from suijin.modules.tools.lib.url_hygiene import url_dedup as _url_dedup
from suijin.modules.tools.lib.url_hygiene import url_merge as _url_merge
from suijin.modules.tools.lib.url_hygiene import url_rewrite as _url_rewrite
from suijin.modules.tools.lib.ux_tools import api_discover as _api_discover
from suijin.modules.tools.lib.ux_tools import collect_all as _collect_all
from suijin.modules.tools.lib.ux_tools import dom_recon as _dom_recon
from suijin.modules.tools.lib.ux_tools import jwt_decode as _jwt_decode
from suijin.modules.tools.lib.ux_tools import response_diff as _response_diff
from suijin.modules.tools.lib.ux_tools import smart_fetch as _smart_fetch
from suijin.modules.tools.lib.web_session import web_session as _web_session


def _mesh_context() -> dict:
    """Who is speaking (identity + swarm), stamped per intent by the worker loop."""
    try:
        from suijin.server.swarm.worker_loop import _MESH_CONTEXT

        return dict(_MESH_CONTEXT.get() or {})
    except Exception:  # noqa: BLE001 — mesh tools degrade to a typed refusal
        return {}


from suijin.server.platform.lib.swallow import now_iso as _now_iso  # ONE stamp format (rule 4)


def _mesh_publish(topic: str, payload: dict) -> bool:
    """Mesh transport = the command bus the swarm already runs."""
    try:
        from suijin.server.mesh.bus import BusClient
        from suijin.server.swarm.lifecycle import _bus_addr

        addr = _bus_addr()
        if not addr:
            return False
        bc = BusClient()
        if not bc.connect(addr[0], addr[1], "mesh-publisher"):
            return False
        bc.publish(topic, payload)
        bc.close()
        return True
    except Exception:  # noqa: BLE001 — the write below is the truth, publish is transport
        return False


def _mesh_send(to: str = "", body: str = "", broadcast: bool = False) -> dict:
    """Send one mesh message (see the catalog line for the isolation rules)."""
    ctx = _mesh_context()
    identity, swarm = str(ctx.get("identity") or ""), str(ctx.get("swarm") or "")
    if not identity or not swarm:
        return {"ok": False, "error": "mesh_send runs inside a swarm agent — no swarm context here"}
    text = str(body or "").strip()
    if not text:
        return {"ok": False, "error": "a body is required"}
    from suijin.server.swarm import mesh_channels, mesh_envelope, mesh_mentions, mesh_roles, mesh_store, registry

    try:
        text = mesh_envelope.check_body(text)  # over the per-message cap → an honest refusal, never a cut
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    definition = registry.load(swarm)
    folder = registry.find_folder(swarm)
    if definition is None or folder is None:
        return {"ok": False, "error": "this swarm has no registry folder"}
    to = "swarm" if broadcast else str(to or "").strip()
    if not to:
        return {"ok": False, "error": "a recipient is required — an agent id, leader-agent, swarm, or broadcast: true"}
    if not mesh_store.SAFE_ID.match(to):
        return {"ok": False, "error": "bad recipient id"}
    role = mesh_roles.resolve_role(folder, identity)
    target = str(definition.get("target") or "general")
    if to == "target":
        perms = registry.leader_permissions(definition)
        if identity != "leader-agent" or not perms.get("mesh_external"):
            with contextlib.suppress(Exception):
                from suijin.server.swarm import audit

                audit.append(folder, "leader.permission.denied", identity,
                             {"axis": "mesh_external", "attempted": "target channel"})
            return {"ok": False, "error": "not granted: only the leader with mesh_external may speak on the target channel"}
        allowed, reason = mesh_roles.publish_allowed(
            swarm_folder=folder, swarm_id=swarm, identity=identity, role=role,
            kind="target", slug=target, swarm_target=target,
        )
        if not allowed:
            return {"ok": False, "error": reason}
        channel = mesh_store.target_channel(registry.targets_root(), target)
        envelope = mesh_store.append_channel(channel, {
            "channel": target, "from": identity, "swarm": swarm,
            "body": text, "ts": _now_iso(),
        })
        published = _mesh_publish(f"/mesh/target/{target}", {"envelope": envelope})
        return {"ok": True, "envelope": envelope, "published": published,
                "note": "on the target-folder channel — other leaders there can read it"}
    # swarm-internal: the gate first (a worker never leaves its swarm; every
    # denial audited), then persist to MY out folder, then publish to the
    # recipient's topic. Mentions expand at publish time (@everyone resolves).
    allowed, reason = mesh_roles.publish_allowed(
        swarm_folder=folder, swarm_id=swarm, identity=identity, role=role,
        kind="swarm", slug=swarm, swarm_target=target,
    )
    if not allowed:
        return {"ok": False, "error": reason}
    members = _swarm_member_ids(folder)
    mentions = mesh_mentions.expand_mentions(text, members)
    envelope = mesh_store.append(folder / "agents" / identity, "out", to, {
        "swarm": swarm, "from": identity, "to": to, "thread": to,
        "role": role, "mentions": mentions,
        "body": text, "ts": _now_iso(),
    })
    for mentioned in mentions:
        if mentioned in members:
            mesh_mentions.queue_wake(
                mesh_channels.node_dir("swarm", swarm, mentioned),
                msg_id=str(envelope.get("hash") or ""), agent=mentioned,
                channel=f"swarm:{swarm}", sender=identity,
            )
    published = _mesh_publish(f"/mesh/{swarm}/{to}", {"envelope": envelope})
    return {"ok": True, "envelope": envelope, "published": published,
            "note": "" if published else "stored; the recipient drains it when next live"}


def _swarm_member_ids(folder) -> list[str]:
    """The swarm's member identities from its folder (the registry's truth)."""
    agents_dir = folder / "agents"
    if not agents_dir.is_dir():
        return []
    return sorted(p.name for p in agents_dir.iterdir() if p.is_dir())


def _mesh_inbox(thread: str = "") -> dict:
    """This agent's received mesh mail (its OWN folder — nothing else is readable here)."""
    ctx = _mesh_context()
    identity, swarm = str(ctx.get("identity") or ""), str(ctx.get("swarm") or "")
    if not identity or not swarm:
        return {"ok": False, "error": "mesh_inbox runs inside a swarm agent"}
    from suijin.server.swarm import mesh_store, registry

    folder = registry.find_folder(swarm)
    if folder is None:
        return {"ok": False, "error": "this swarm has no registry folder"}
    identity_dir = folder / "agents" / identity
    if thread:
        if not mesh_store.SAFE_ID.match(thread):
            return {"ok": False, "error": "bad thread id"}
        return {"ok": True, "thread": thread, "entries": mesh_store.read(identity_dir, "in", thread)[-50:]}
    names = mesh_store.threads(identity_dir, "in")
    return {"ok": True, "threads": names,
            "note": "pass thread=<name> to read one" if names else "your inbox is empty"}


def _mesh_read(identity: str = "", thread: str = "") -> dict:
    """The leader reads an agent's thread — ONLY with mesh_supervisor, and the read
    itself lands in the audit chain (supervision is never silent)."""
    ctx = _mesh_context()
    me, swarm = str(ctx.get("identity") or ""), str(ctx.get("swarm") or "")
    if not me or not swarm:
        return {"ok": False, "error": "mesh_read runs inside a swarm agent"}
    from suijin.server.swarm import mesh_store, registry

    definition = registry.load(swarm)
    folder = registry.find_folder(swarm)
    if definition is None or folder is None:
        return {"ok": False, "error": "this swarm has no registry folder"}
    perms = registry.leader_permissions(definition)
    if me != "leader-agent" or not perms.get("mesh_supervisor"):
        with contextlib.suppress(Exception):
            from suijin.server.swarm import audit

            audit.append(folder, "leader.permission.denied", me,
                         {"axis": "mesh_supervisor", "attempted": f"read {identity}"})
        return {"ok": False, "error": "not granted: reading another agent's thread needs mesh_supervisor"}
    who = str(identity or "").strip()
    if not who or not mesh_store.SAFE_ID.match(who):
        return {"ok": False, "error": "whose thread? pass identity=<agent id>"}
    identity_dir = folder / "agents" / who
    names = mesh_store.threads(identity_dir, "in")
    if thread:
        entries = mesh_store.read(identity_dir, "in", thread)[-50:]
    else:
        thread = names[0] if names else ""
        entries = mesh_store.read(identity_dir, "in", thread)[-50:] if thread else []
    with contextlib.suppress(Exception):
        from suijin.server.swarm import audit

        audit.append(folder, "leader.mesh.read", me, {"identity": who, "thread": thread, "entries": len(entries)})
    return {"ok": True, "identity": who, "thread": thread, "threads": names, "entries": entries}


def _librarian_recall(query: str = "", limit: int = 8) -> str:
    """Route shim — the ledger lives in the agent layer (engagement-owned).
    Function-local import: the kernel boundary law forbids module-level
    tools→agent imports."""
    from suijin.modules.agent.lib import librarian as _lb

    return _lb.recall(query=query, limit=limit)


def _kb_read_tool(path: str) -> str:
    from suijin.modules.knowledge.lib.kb import read_doc

    try:
        source, rel, content = read_doc(path)
    except (FileNotFoundError, ValueError) as e:
        return f"Error: {e}"
    from suijin.modules.platform.lib.runtime import truncate

    return f"--- [{source}] {rel} ({len(content):,} chars)\n" + truncate(content, 20000)


def _target_dossier_tool(target: str) -> str:
    try:
        from suijin.modules.ops.lib.dossier import build_dossier, render_dossier

        return render_dossier(build_dossier(target))
    except ValueError as e:
        return f"Error: {e}"


# ── Re-export the public tool surface ─────────────────────────────────
from suijin.modules.tools.lib import local_ops, local_recon, shell_session
from suijin.modules.tools.lib.job_registry import _job_lock, _jobs  # noqa: F401 — re-exports (THE registry)
from suijin.modules.tools.lib.metasploit import (
    _msf_console_fallback,
    _msf_rpc_connect,
    msf_check,
    msf_command,
    msf_run,
    msf_sessions,
)
from suijin.modules.tools.lib.modes import check_mode_restrictions
from suijin.modules.tools.lib.reporting import (
    _attack_tree,
    _diff_resp,
    _export_burp,
    _export_html,
    _gen_report,
    _payload_gen,
    _rate_all,
    _rate_check,
)


def _strip_home_dup(fp: str) -> str:
    """Absolute paths that already point INSIDE the engagement home get
    the home prefix stripped — the terminal writes /eng/home/Users/...,
    read_file resolved it to /eng/home/eng/home/Users/... (ghost files).
    Best-effort; anything odd passes through untouched."""
    try:
        from suijin.modules.platform.lib.workspace import home_dir

        home = str(home_dir())
        s = str(fp or "")
        if s.startswith(home + "/"):
            return s[len(home) :].lstrip("/")
        return s
    except Exception:
        return str(fp or "")


def _tool_search(query: str, limit: int = 8) -> str:
    """LAZY REGISTRY (2026-10-20, CyberStrike adaptation): keyword search
    over the routed tool set — name + one-line description + the usage
    doc when a contract carries one. Lets the always-on catalog stay
    lean while full calling docs stay one call away."""
    try:
        q = str(query or "").strip().lower()
        if not q:
            return "Error: query required (e.g. tool_search('jwt'))"
        terms = [t for t in q.replace(",", " ").split() if len(t) > 1]
        scored: list[tuple[int, str]] = []
        for name, desc in _TOOL_DESCRIPTIONS().items():
            hay = f"{name} {desc}".lower()
            score = sum(hay.count(t) * (3 if t in name else 1) for t in terms)
            if score > 0:
                scored.append((score, name))
        scored.sort(reverse=True)
        if not scored:
            return (
                f"no tool matches {terms!r} — the catalog also lists everything via the `tools` tool; "
                "execute_terminal covers anything shell-shaped."
            )
        out = [f"TOOL SEARCH '{query}' (top {min(limit, len(scored))} of {len(scored)}):"]
        for _, name in scored[: max(1, limit)]:
            desc = str(_TOOL_DESCRIPTIONS().get(name) or "")[:160]
            out.append(f"- {name}: {desc}")
            doc = _usage_doc(name)
            if doc:
                out.append(f"  usage: {doc[:300]}")
        return "\n".join(out)
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


def _TOOL_DESCRIPTIONS() -> dict[str, str]:
    """Name -> one-line description, parsed from the catalog prompt."""
    global _TOOL_DESC_CACHE
    if _TOOL_DESC_CACHE is not None:
        return _TOOL_DESC_CACHE
    import re as _re_desc

    # PUBLISH THE CACHE BEFORE READING THE CATALOG. get_tool_catalog() calls
    # this function on its tail (via catalog_budget_line); the old order
    # recursed catalog -> descriptions -> catalog until Python raised, and the
    # suppression hid it. Audit 2026-12-02 measured 661 pack rescans, ~9s, and
    # a pack-tool registry left empty — every pack tool then answered
    # TOOL NOT FOUND.
    desc: dict[str, str] = {}
    _TOOL_DESC_CACHE = desc
    with contextlib.suppress(Exception):
        src = get_tool_catalog()
        for m in _re_desc.finditer(r"- \*\*([a-z0-9_]+)\*\* [—-] (.+)", src):
            desc[m.group(1)] = m.group(2).strip()
    return desc


def catalog_budget_line() -> str:
    """The agent-visible budget (CyberStrike lazy-registry adaptation):
    one line telling the model what the catalog costs and that
    tool_search exists for the rest.

    Counts from the description cache or the route table — NEVER by calling
    get_tool_catalog(), which is what made the catalog builder re-enter
    itself (audit 2026-12-02)."""
    with contextlib.suppress(Exception):
        n = len(_TOOL_DESC_CACHE or {}) or len(list_route_tools())
        return (
            f"[tool catalog: {n} tools indexed — find any by keyword with tool_search(query); "
            "usage docs ride the result]"
        )
    return ""


def _usage_doc(name: str) -> str:
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.tool_contracts import usage_docs

        block = str(usage_docs(limit=99))
        # pull this tool's section from the combined doc
        marker = f"## {name}"
        i = block.find(marker)
        if i < 0:
            return ""
        j = block.find("\n## ", i + 3)
        return block[i : j if j > i else i + 400].strip()
    return ""


_TOOL_DESC_CACHE: dict[str, str] | None = None
#: get_tool_catalog() memo, invalidated by loader.generation() (audit 2026-12-02).
class _CatalogMemo:
    """Catalog text + the pack-scan generation it was built from.

    A holder object, not a bare module dict: the module-global lint
    (test_no_new_module_globals) bans new dicts/lists at module level, and it
    is right — this is one object with one owner, not a new state machine.
    """

    __slots__ = ("gen", "text")

    def __init__(self) -> None:
        self.gen = -1
        self.text = ""


_CATALOG_CACHE = _CatalogMemo()


def _completion_status() -> str:
    from suijin.modules.agent.lib.completion_scoreboard import render_scoreboard
    from suijin.modules.tools.lib.services import get as _svc

    state = _svc("agent_state") or {}
    if not state:
        return "Error: no engagement state available yet"
    return render_scoreboard(state)


def _obs_status() -> str:
    from suijin.modules.agent.lib.observation import status

    return status()


def _obs_record_result(args: dict, result: str) -> None:
    """Observation engine: record HTTP call with ACTUAL response status/size."""
    try:
        from suijin.modules.agent.lib.observation import _is_test_env

        if _is_test_env():
            return  # never record during tests — state pollution
    except ImportError:
        pass
    try:
        from suijin.modules.agent.lib.observation import record

        status = 0
        size = len(result) if result else 0
        import re as _re

        m = _re.search(r"(?:Status:|HTTP/\d.\s+|CODE=)(\d{3})", str(result or ""))
        if m:
            status = int(m.group(1))
        record(
            endpoint=str(args.get("url") or ""),
            method=str(args.get("method") or "GET"),
            credential=str(args.get("credential") or "anon"),
            params=args.get("body") if isinstance(args.get("body"), dict) else {},
            status=status,
            resp_size=size,
        )
    except Exception:  # noqa: BLE001 - traffic bookkeeping is best-effort, never a failed tool call
        import logging

        logging.getLogger("suijin").debug("traffic log entry not recorded", exc_info=True)


def _obs_wrap(args: dict, result) -> str:
    """Wrap an HTTP tool call: execute, then record for the observation engine."""
    _result = str(result)
    _obs_record_result(args, _result)
    return _result


from suijin.modules.tools.lib.terminal import execute_terminal

__all__ = [
    # guardrails
    "_BLOCKED_PATTERNS",
    "confirm_global_action",
    "is_dangerous",
    # workspace
    "WORKSPACE_DIR",  # noqa: F822 — via module __getattr__ delegation
    "resolve_workspace_path",  # noqa: F822 — via module __getattr__ delegation
    # runtime
    "BASE_DIR",  # noqa: F822 — via module __getattr__ delegation
    "DB_PATH",  # noqa: F822 — via module __getattr__ delegation
    "PROJECT_DIR",  # noqa: F822 — via module __getattr__ delegation
    "_job_lock",
    "_jobs",
    "_recon_state",  # noqa: F822 — via module __getattr__ delegation
    "get_proxy",  # noqa: F822 — via module __getattr__ delegation
    "global_session",  # noqa: F822 — via module __getattr__ delegation
    "reset_recon_state",  # noqa: F822 — via module __getattr__ delegation
    "set_proxy",  # noqa: F822 — via module __getattr__ delegation
    "truncate",  # noqa: F822 — via module __getattr__ delegation
    # terminal / http
    "execute_terminal",
    "shell_start",  # noqa: F822 — persistent-shell toolkit
    "shell_send",  # noqa: F822
    "shell_stop",  # noqa: F822
    "shell_list",  # noqa: F822
    "local_sys_info",  # noqa: F822
    "local_priv_check",  # noqa: F822
    "local_services",  # noqa: F822
    "local_users",  # noqa: F822
    "local_sched",  # noqa: F822
    "local_cred_hunt",  # noqa: F822
    "local_proc",  # noqa: F822
    "local_net",  # noqa: F822
    "local_lpe_scan",  # noqa: F822
    "local_suid_audit",  # noqa: F822
    "local_path_hijack",  # noqa: F822
    "local_service_hijack",  # noqa: F822
    "local_docker_sock",  # noqa: F822
    "local_hist_search",  # noqa: F822
    "local_env_secrets",  # noqa: F822
    "local_file_find",  # noqa: F822
    "local_mounts",  # noqa: F822
    "ssh_exec",  # noqa: F822
    "ssh_pull",  # noqa: F822
    "ssh_push",  # noqa: F822
    "ssh_inventory",  # noqa: F822
    "apply_patch",
    "http_request",
    "read_file",
    "write_file",
    # report_finding / auth_diff / mark_dead / browser_open / browser_eval /
    # browser_network are deliberately NOT here: they are ROUTE-ONLY tools
    # (lambdas in _build_routes resolve their owning modules lazily) and are
    # NOT module attributes of this file — probing them raised AttributeError
    # (triage 2026-12-12). Nothing consumes __all__; listing them lied about
    # the import surface.
    # metasploit
    "_msf_console_fallback",
    "_msf_rpc_connect",
    "msf_check",
    "msf_command",
    "msf_run",
    "msf_sessions",
    # intel
    "NVD_BASE",
    "NOTES_DIR",
    "_extract_cvss",
    "_is_kev",
    "check_knowledge",
    "record_finding",
    "search_cve",
    "search_kb",
    "write_note",
    # kb toolkit
    "anonymize_report",  # noqa: F822 — via module __getattr__ delegation
    "extract_payloads",  # noqa: F822 — via module __getattr__ delegation
    "find_wordlist",  # noqa: F822 — via module __getattr__ delegation
    "kb_stats",  # noqa: F822 — via module __getattr__ delegation
    "mine_failures",  # noqa: F822 — via module __getattr__ delegation
    "suggest_exploit",  # noqa: F822 — via module __getattr__ delegation
    "wordlist_tool",  # noqa: F822 — via module __getattr__ delegation
    # jobs
    "_job_cancel",
    "_job_list",
    "_job_output",
    "_job_status",
    "_job_wait",
    # reporting
    "_attack_tree",
    "_diff_resp",
    "_gen_report",
    "_payload_gen",
    "_rate_all",
    "_rate_check",
    # aux
    "_edit_skill",
    "_list_own_files",
    "_list_skills",
    "_pip_install",
    "_web_search",
    "_fetch_resource",
    "_web_fetch",
    "_write_tool",
    # routing
    "route_tool",
    "get_tool_catalog",
    "list_route_tools",
]


def _recon_chain_route(target, config, ports=None):
    from suijin.modules.tools.lib.recon import recon_chain

    return recon_chain(target, config=config, ports=ports)


def _inventory_fn():
    """Lazily import tool_inventory (boundary rule: no circular imports)."""
    from suijin.modules.tool_inventory.main import tool_inventory

    return tool_inventory


def _rows_fn():
    """Lazily import the rows tools (boundary rule)."""
    from suijin.server.agent.lib import rows_tools

    return rows_tools


def _traffic_fn():
    from suijin.server.tools.lib import traffic_index

    return traffic_index


def _retest_fn():
    from suijin.server.tools.lib import retest

    return retest


def _chain_fn():
    """Lazily import the chain engine (boundary rule: no circular imports)."""
    from suijin.server.tools.lib import chain_engine

    return chain_engine


#: route tables memoized by their config fingerprint (audit 2026-12-02):
#: `_build_routes` constructs ~400 closures and imports a dozen modules, and
#: route_tool called it on EVERY tool call. Keyed by content, not identity,
#: because callers pass a fresh {} or a fresh load_config() dict each time.
class _RouteCache:
    """Route tables memoized by config fingerprint (see _routes_for)."""

    __slots__ = ("tables",)

    def __init__(self) -> None:
        self.tables: dict[str, dict] = {}


_ROUTE_CACHE = _RouteCache()
_MAX_ROUTE_CACHE = 8


def _config_fingerprint(config) -> str:
    try:
        return json.dumps(config or {}, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 — unserializable config still needs a key
        return repr(sorted((config or {}).items(), key=lambda kv: str(kv[0])))


def _routes_for(config) -> dict:
    """The route table for this config, built at most once per distinct config."""
    fingerprint = _config_fingerprint(config)
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("SUIJIN_NO_ROUTE_CACHE"):
        # The suite monkeypatches symbols (d.http_request, d.search_kb) and
        # expects the table built from them. A cached table would keep the
        # original functions and make those tests lie. Same escape hatch for a
        # live operator debugging a patched tool.
        return _build_routes(config)
    cached = _ROUTE_CACHE.tables.get(fingerprint)
    if cached is not None:
        return cached
    table = _build_routes(config)
    if len(_ROUTE_CACHE.tables) >= _MAX_ROUTE_CACHE:
        _ROUTE_CACHE.tables.clear()
    _ROUTE_CACHE.tables[fingerprint] = table
    return table


def reset_route_cache() -> None:
    """Test/operator seam: drop memoized route tables."""
    _ROUTE_CACHE.tables.clear()


def _build_routes(config):
    from suijin.modules.knowledge.lib.kb_tools import (
        anonymize_report,
        extract_payloads,
        find_wordlist,
        kb_stats,
        mine_failures,
        suggest_exploit,
        wordlist_tool,
    )

    routes = {
        "execute_terminal": lambda a: execute_terminal(
            a.get("cmd") or a.get("command"),
            timeout=int(a.get("timeout", 30) or 30),
            # KWARG TOLERANCE (2026-10-17): the model habitually rides
            # decision fields (auto_actions, thought) into tool args —
            # a TypeError burned a retry twice in the google run. Extra
            # keys are dropped here, never fatal.
            **({"cwd": a["cwd"]} if isinstance(a.get("cwd"), str) and a.get("cwd") else {}),
        ),
        # persistent shells — local-device work (cwd/env survive between sends)
        "shell_start": lambda a: shell_session.shell_start(shell=a.get("shell", ""), cwd=a.get("cwd", "")),
        "shell_send": lambda a: shell_session.shell_send(
            a.get("session_id", a.get("session", "")),
            a.get("cmd") or a.get("command"),
            timeout=int(a.get("timeout", 30)),
        ),
        "shell_stop": lambda a: shell_session.shell_stop(
            a.get("session_id", a.get("session", "all" if a.get("all") else ""))
        ),
        "shell_list": lambda a: shell_session.shell_list(),
        # local-device toolkit — recon half (read-only enumeration)
        "local_sys_info": lambda a: local_recon.local_sys_info(),
        "local_priv_check": lambda a: local_recon.local_priv_check(),
        "local_services": lambda a: local_recon.local_services(),
        "local_users": lambda a: local_recon.local_users(),
        "local_sched": lambda a: local_recon.local_sched(),
        "local_cred_hunt": lambda a: local_recon.local_cred_hunt(),
        "local_proc": lambda a: local_recon.local_proc(a.get("pattern", "")),
        "local_net": lambda a: local_recon.local_net(),
        # local-device toolkit — exploitation half
        "local_lpe_scan": lambda a: local_ops.local_lpe_scan(),
        "local_suid_audit": lambda a: local_ops.local_suid_audit(),
        "local_path_hijack": lambda a: local_ops.local_path_hijack(),
        "local_service_hijack": lambda a: local_ops.local_service_hijack(),
        "local_docker_sock": lambda a: local_ops.local_docker_sock(),
        "local_hist_search": lambda a: local_ops.local_hist_search(a.get("pattern", "")),
        "local_env_secrets": lambda a: local_ops.local_env_secrets(),
        "local_file_find": lambda a: local_ops.local_file_find(
            a.get("name", ""), int(a.get("newer_than_days", 0) or 0), a.get("root", "/")
        ),
        "local_mounts": lambda a: local_ops.local_mounts(),
        # ssh-reached target interaction
        "ssh_exec": lambda a: local_ops.ssh_exec(
            a.get("host", ""),
            a.get("cmd", ""),
            user=a.get("user", ""),
            port=int(a.get("port", 22) or 22),
            key=a.get("key", ""),
            timeout=int(a.get("timeout", 60) or 60),
        ),
        "ssh_pull": lambda a: local_ops.ssh_pull(
            a.get("host", ""),
            a.get("remote_path", ""),
            a.get("local_path", ""),
            user=a.get("user", ""),
            port=int(a.get("port", 22) or 22),
            key=a.get("key", ""),
        ),
        "ssh_push": lambda a: local_ops.ssh_push(
            a.get("host", ""),
            a.get("local_path", ""),
            a.get("remote_path", ""),
            user=a.get("user", ""),
            port=int(a.get("port", 22) or 22),
            key=a.get("key", ""),
        ),
        "ssh_inventory": lambda a: local_ops.ssh_inventory(),
        "search_kb": lambda a: _intel.search_kb(a.get("keyword"), limit=a.get("limit") or 5),
        # SPA attack-surface mining (one call instead of hand-rolled curl+grep)
        "js_bundle_analyze": lambda a: js_bundle_analyze(a.get("url", "")),
        "fetch_authorization_page": lambda a: _fetch_auth_page(a.get("target", ""), a.get("url", "")),
        "google_key_probe": lambda a: google_key_probe(a.get("key", "")),
        "source_map_probe": lambda a: source_map_probe(a.get("url", "")),
        "url_dedup": lambda a: _url_dedup(
            a.get("urls") or [], keep_per_template=int(a.get("keep_per_template", 5) or 5)
        ),
        "url_rewrite": lambda a: _url_rewrite(a.get("urls") or [], value=str(a.get("value", "FUZZ") or "FUZZ")),
        "url_merge": lambda a: _url_merge(str(a.get("path") or ""), a.get("urls") or []),
        "csrf_extract": lambda a: _csrf_extract(str(a.get("url") or "")),
        "ssrf_listener": lambda a: _ssrf_listener(
            action=str(a.get("action", "start") or "start"), port=int(a.get("port", 0) or 0)
        ),
        "ensure_tools": lambda a: _ensure_tools(
            a.get("tools"), install=str(a.get("install", "true")).lower() not in ("false", "0", "no")
        ),
        "tool_search": lambda a: _tool_search(str(a.get("query") or ""), limit=int(a.get("limit", 8) or 8)),
        "kb_read": lambda a: _kb_read_tool(a.get("path", "")),
        "normalize_output": lambda a: normalize_output(a.get("output", ""), kind=a.get("kind", "auto")),
        "target_dossier": lambda a: _target_dossier_tool(a.get("target", "")),
        "mesh_status": lambda a: _mesh_tool("status", a),
        "mesh_read": lambda a: _mesh_tool("read", a),
        "mesh_broadcast": lambda a: _mesh_tool("broadcast", a),
        "mesh_dm": lambda a: _mesh_tool("dm", a),
        "mesh_ask": lambda a: _mesh_tool("ask", a),
        "mesh_reply": lambda a: _mesh_tool("reply", a),
        "cheatsheet_note": lambda a: _cheatsheet_tool(a),
        "mutate_wordlist": lambda a: _wordlist.mutate_wordlist(
            a.get("seeds"),
            out=a.get("out", "wordlists/mutated.txt"),
            leet=bool(a.get("leet", True)),
            years=bool(a.get("years", True)),
            suffixes=bool(a.get("suffixes", True)),
        ),
        "cewl_words": lambda a: _wordlist.cewl_words(
            a.get("url", ""), out=a.get("out"), min_len=int(a.get("min_len", 3)), max_len=int(a.get("max_len", 24))
        ),
        # Knowledge-base toolkit (offline)
        "kb_stats": lambda a: kb_stats(),
        "find_wordlist": lambda a: find_wordlist(a.get("keyword"), extract=a.get("extract", True)),
        "suggest_exploit": lambda a: suggest_exploit(a.get("service"), a.get("version", "")),
        "extract_payloads": lambda a: extract_payloads(a.get("keyword"), max_payloads=int(a.get("max_payloads", 10))),
        "wordlist_tool": lambda a: wordlist_tool(
            a.get("action"),
            a.get("files"),
            out=a.get("out", ""),
            min_len=int(a.get("min_len", 1)),
            max_len=int(a.get("max_len", 256)),
        ),
        "mine_failures": lambda a: mine_failures(max_clusters=int(a.get("max_clusters", 5))),
        "anonymize_report": lambda a: anonymize_report(a.get("file_path", "")),
        "http_request": lambda a: _obs_wrap(
            a,
            http_request(
                a.get("method", "GET"),
                a.get("url"),
                a.get("headers"),
                a.get("body"),
                credential=a.get("credential", ""),
            ),
        ),
        "bypass_403": lambda a: _bypass_403(a.get("url", "")),
        "skill_search": lambda a: _skill_search(a.get("query", ""), limit=int(a.get("limit", 10))),
        "skill_load": lambda a: _skill_load(a.get("skill_id", a.get("id", ""))),
        "dispatch_testers": lambda a: _dispatch_testers(
            url=a.get("url", ""),
            method=a.get("method", "GET"),
            params=a.get("params"),
            body_fields=a.get("body_fields"),
            lanes=a.get("lanes"),
            max_lanes=int(a.get("max_lanes", 4)),
        ),
        "select_lanes": lambda a: _select_lanes(
            url=a.get("url", ""),
            method=a.get("method", "GET"),
            params=a.get("params"),
            body_fields=a.get("body_fields"),
            session_creds=int(a.get("session_creds", 0)),
        ),
        "proxy_capture": lambda a: _proxy_capture(
            port=int(a.get("port", 0)),
            target_host=a.get("target_host", ""),
            target_port=int(a.get("target_port", 0)),
        ),
        "crawl": lambda a: _crawl(
            url=a.get("url", ""), max_pages=int(a.get("max_pages", 20)), credential=a.get("credential", "")
        ),
        "http_replay": lambda a: _obs_wrap(
            a,
            _http_replay(
                request_id=a.get("request_id", ""),
                method=a.get("method", "GET"),
                url=a.get("url", ""),
                headers=a.get("headers"),
                body=a.get("body", ""),
                mutations=a.get("mutations"),
                codec=a.get("codec"),
                codec_field=a.get("codec_field", ""),
                credential=a.get("credential", ""),
                unauthenticated=bool(a.get("unauthenticated")),
                compare=a.get("compare"),
                sweep=a.get("sweep"),
                follow_redirects=bool(a.get("follow_redirects")),
                timeout=int(a.get("timeout", 30)),
                allow_internal=bool(a.get("allow_internal")),
            ),
        ),
        "http_replay_raw": lambda a: _http_replay_raw(
            host=a.get("host", ""),
            port=int(a.get("port", 443)),
            tls=bool(a.get("tls", True)),
            data=a.get("data", ""),
            timeout=int(a.get("timeout", 15)),
        ),
        "register_credential": lambda a: _register_credential(
            name=a.get("name", ""), headers=a.get("headers"), cookies=a.get("cookies", "")
        ),
        "list_credentials": lambda a: _list_credentials(),
        "web_session": lambda a: _web_session(action=a.get("action", "summary")),
        "memory_recall": lambda a: _librarian_recall(query=a.get("query", ""), limit=int(a.get("limit", 8) or 8)),
        "mesh_send": lambda a: _mesh_send(
            to=a.get("to", ""),
            body=a.get("body", ""),
            broadcast=bool(a.get("broadcast", False)),
        ),
        "mesh_inbox": lambda a: _mesh_inbox(thread=a.get("thread", "")),
        # NEVER SHADOW THE CROSS-SESSION mesh_read (agent/lib/mesh): this one is the
        # swarm-folder supervisor read and keeps its own name.
        "mesh_thread_read": lambda a: _mesh_read(identity=a.get("identity", ""), thread=a.get("thread", "")),
        "coverage_check": lambda a: _coverage_check(
            action=a.get("action", "summary"),
            asset=a.get("asset", ""),
            vuln_class=a.get("vuln_class", ""),
            status=a.get("status", ""),
            evidence=a.get("evidence", ""),
            request_sent=a.get("request_sent", ""),
            reason=a.get("reason", ""),  # contract drift fix (2026-11-03)
            kind=a.get("kind", ""),
            subject=a.get("subject", ""),
            text=a.get("text", ""),
            assets=a.get("assets"),
        ),
        "completion_status": lambda a: _completion_status(),
        "observation_status": lambda a: _obs_status(),
        "surface_expand": lambda a: _surface_expand(
            url=a.get("url", ""),
            names=a.get("names"),
            depth=int(a.get("depth", 1)),  # contract drift fix (2026-11-03)
            include_derived=bool(a.get("include_derived", True)),
            timeout=int(a.get("timeout", 15)),
            allow_internal=bool(a.get("allow_internal")),
        ),
        "inject_probe": lambda a: _inject_probe(
            url=a.get("url", ""),
            method=a.get("method", "GET"),
            headers=a.get("headers"),
            body=a.get("body", ""),
            vuln_class=a.get("vuln_class", "xss"),
            field=a.get("field", "q"),
            payloads=a.get("payloads"),  # contract drift fix (2026-11-03)
            sink_contexts=a.get("sink_contexts"),  # contract drift fix
            in_body=bool(a.get("in_body")),
            request_id=a.get("request_id", ""),
            timeout=int(a.get("timeout", 20)),
            allow_internal=bool(a.get("allow_internal")),
        ),
        "adjust_config": lambda a: _adjust_config(**(a or {})),
        "payload_mutate": lambda a: _payload_mutate(
            a.get("payload", ""), blocked_response=a.get("blocked_response", ""), vuln_class=a.get("vuln_class", "")
        ),
        "race_test": lambda a: _race_test(
            url=str(a.get("url") or a.get("target") or ""),
            method=str(a.get("method") or "POST"),
            payload=str(a.get("payload") or a.get("body") or ""),
            count=int(a.get("count") or a.get("concurrent") or 5),
            delay_ms=int(a.get("delay_ms") or 0),
            headers=a.get("headers") or {},
        ),
        "cred_matrix": lambda a: _cred_matrix(
            objects=a.get("objects") or [],
            credentials=a.get("credentials") or [],
            method=str(a.get("method") or "GET"),
            base_url=str(a.get("base_url") or ""),
        ),
        "api_discover": lambda a: _api_discover(
            url=str(a.get("url") or a.get("target") or ""),
            click_interactive=bool(a.get("click", a.get("click_interactive", True))),
            max_clicks=int(a.get("max_clicks") or 8),
        ),
        "dom_recon": lambda a: _dom_recon(),
        "smart_fetch": lambda a: _smart_fetch(
            url=str(a.get("url") or ""),
            method=str(a.get("method") or "GET"),
            body=str(a.get("body") or a.get("data") or ""),
            headers=a.get("headers") or {},
        ),
        "jwt_decode": lambda a: _jwt_decode(str(a.get("token") or a.get("jwt") or "")),
        "response_diff": lambda a: _response_diff(
            url_a=str(a.get("url_a") or a.get("url1") or ""),
            url_b=str(a.get("url_b") or a.get("url2") or ""),
            method=str(a.get("method") or "GET"),
            body_a=str(a.get("body_a") or ""),
            body_b=str(a.get("body_b") or ""),
            headers=a.get("headers") or {},
        ),
        "collect_all": lambda a: _collect_all(),
        "auth_forge": lambda a: _auth_forge(
            token=str(a.get("token") or ""),
            test_url=str(a.get("test_url") or a.get("url") or ""),
            method=str(a.get("method") or "GET"),
            body=str(a.get("body") or ""),
        ),
        "param_pollute": lambda a: _param_pollute(
            url=str(a.get("url") or ""),
            params=a.get("params") or {},
            method=str(a.get("method") or "GET"),
        ),
        "graphql_attack": lambda a: _graphql_attack(
            endpoint=str(a.get("endpoint") or a.get("url") or ""),
            headers=a.get("headers") or {},
        ),
        "mass_assign": lambda a: _mass_assign(
            endpoint=str(a.get("endpoint") or a.get("url") or ""),
            known_fields=a.get("known_fields") or a.get("fields") or {},
            attack_fields=a.get("attack_fields"),
            method=str(a.get("method") or "POST"),
        ),
        "header_enforce": lambda a: _header_enforce(str(a.get("url") or "")),
        "origin_confuse": lambda a: _origin_confuse(str(a.get("url") or "")),
        "state": lambda a: _state(
            action=str(a.get("action") or "list"),
            name=str(a.get("name") or ""),
            value=str(a.get("value") or ""),
        ),
        "tools": lambda a: _tools(str(a.get("category") or "")),
        "help": lambda a: _help_tool(str(a.get("tool") or a.get("name") or "")),
        "code_harness": lambda a: _code_harness(
            a.get("goal", ""),
            language=a.get("language", "python"),
            code=a.get("code", ""),
            run_cmd=a.get("run_cmd", ""),
            success_regex=a.get("success_regex", ""),
            fail_regex=a.get("fail_regex", ""),
            filename=a.get("filename", ""),
            timeout_s=int(a.get("timeout_s", 30)),
            max_cycles=int(a.get("max_cycles", 3)),
        ),
        # PATH-JAIL STRIP + ALIASES (2026-10-17): the model writes via
        # terminal (absolute paths incl. the engagement home), then
        # read_file prepends the home AGAIN — /eng/home/Users/... ghost
        # paths burned iterations in the google run. Strip a leading
        # engagement-home prefix from absolute paths; accept path= alias.
        "read_file": lambda a: read_file(_strip_home_dup(a.get("file_path") or a.get("path") or "")),
        "write_file": lambda a: write_file(
            _strip_home_dup(a.get("file_path") or a.get("path") or ""), a.get("content", "")
        ),
        "apply_patch": lambda a: apply_patch(a.get("vulnerability"), a.get("file_path", "lab.py")),
        "claim_flag": lambda a: f"OBJECTIVE MET: {a.get('flag')}",
        # Recon orchestration
        "recon_chain": lambda a: _recon_chain_route(a.get("target"), config, a.get("ports")),
        # Metasploit tools
        "msf_check": lambda a: msf_check(config),
        "msf_command": lambda a: msf_command(a.get("cmd") or a.get("command"), config),
        "msf_run": lambda a: msf_run(a.get("module"), a.get("payload"), a.get("options") or {}, config),
        "msf_sessions": lambda a: msf_sessions(a.get("action", "list"), a.get("id"), config),
        # CVE / vulnerability intelligence
        "search_cve": lambda a: search_cve(
            a.get("software"), config, version=a.get("version"), limit=int(a.get("limit", 5))
        ),
        # Oracle / knowledge graph
        "check_knowledge": lambda a: check_knowledge(a.get("target"), payload=a.get("payload"), config=config),
        "record_finding": lambda a: record_finding(
            a.get("target"), a.get("finding_type"), a.get("rule"), evidence=a.get("evidence", ""), config=config
        ),
        # the vulnerability path — record_finding's enum is DEFENSIVE
        # intel (waf/rate_limit/blocks); real vulns died in rejection
        # loops (72 calls one night). Lands on the swarm honest board.
        "report_finding": lambda a: _vuln_report(
            a.get("target", ""), a.get("title", ""), a.get("severity", "low"),
            a.get("vuln_type", a.get("type", "other")), evidence=a.get("evidence", ""),
            url=a.get("url", ""), config=config,
        ),
        # SHARED browser daemon — one chromium, per-agent contexts.
        # Auto-starts on first call; contexts carry the suijin-auth jar
        # for the target when a session file exists (browser=<session>).
        # dead-region broadcast — the swarm never retraces a corpse
        "mark_dead": lambda a: _mark_dead_fn(
            a.get("region", ""), reason=a.get("reason", ""), engagement=a.get("engagement", "_default")),
        "browser_open": lambda a: _browser_client().call(
            {"agent": str(a.get("agent") or os.environ.get("SUIJIN_IDENTITY") or "anon"),
             "session": str(a.get("browser", "") or ""),
             "op": "goto", "url": str(a.get("url", ""))}),
        "browser_eval": lambda a: _browser_client().call(
            {"agent": str(a.get("agent") or os.environ.get("SUIJIN_IDENTITY") or "anon"),
             "session": str(a.get("browser", "") or ""),
             "op": "eval", "js": str(a.get("js", ""))}),
        "browser_network": lambda a: _browser_client().call(
            {"agent": str(a.get("agent") or os.environ.get("SUIJIN_IDENTITY") or "anon"),
             "session": str(a.get("browser", "") or ""),
             "op": "requests"}),
        # differential authorization — the IDOR method as ONE call
        "auth_diff": lambda a: _auth_diff_fn(
            a.get("url_template", ""), a.get("object_refs", ""),
            session_a=a.get("session_a", ""), session_b=a.get("session_b", ""),
            method=a.get("method", "GET"), body_template=a.get("body_template", ""),
            extra_headers=a.get("extra_headers", ""), config=config,
        ),
        # Worklist clearing (2026-09-15): the mechanism the worklist
        # contract always promised — mark a probed-and-clean surface DONE
        # by naming the concrete defense. Consumed by mode_governor.
        "surface_verdict": lambda a: _intel.surface_verdict(
            a.get("surface"), a.get("verdict"), defense=a.get("defense", ""), config=config
        ),
        # THE KIT VISIBILITY FIX (2026-10-29): the classic set was routed
        # but INVISIBLE — no catalog entry, so the agent never reached for
        # nmap/gobuster/katana/ffuf. tool_inventory shows everything.
        "tool_inventory": lambda a: _inventory_fn()(),
        # ROWS TOOLS (2026-11-03, wall-memo slice 2d): the model writes
        # state that survives compaction — one fact per intent, not per curl
        "record_fact": lambda a: _rows_fn().rows_record_fact(
            a.get("summary", ""), a.get("evidence", ""), a.get("asset_id", ""), bool(a.get("observed", True)), float(a.get("confidence", 0.8))
        ),
        "insert_asset": lambda a: _rows_fn().rows_insert_asset(a.get("name", ""), a.get("atype", ""), a.get("parent", "")),
        "add_intent": lambda a: _rows_fn().rows_add_intent(a.get("text", ""), a.get("parent_fact", "")),
        "set_intent": lambda a: _rows_fn().rows_set_intent(a.get("iid", ""), a.get("state", ""), a.get("note", "")),
        "rows_snapshot": lambda a: _rows_fn().rows_snapshot_tool(),
        # TRAFFIC INDEX (slice 3): every request searchable
        "traffic_search": lambda a: _traffic_fn().traffic_search(
            a.get("host", ""), a.get("body", ""), int(a.get("status", 0) or 0), int(a.get("limit", 3) or 3)
        ),
        "traffic_get": lambda a: _traffic_fn().traffic_get(int(a.get("id", 0) or 0)),
        # RETEST (slice 5): a finding's life after the run
        "retest_finding": lambda a: _retest_fn().retest_finding(a.get("finding_id", ""), config=config),
        # CHAIN ENGINE (2026-10-29): curated chain templates — indicator
        # firing suggests them at observation time; the loom holds the plan.
        "chain_suggest": lambda a: _chain_fn().suggest(str(a.get("template", ""))),
        "chain_lookup": lambda a: _chain_fn().lookup(
            str(a.get("query", "")), stage=str(a.get("stage", "")), limit=int(a.get("limit", 8) or 8)
        ),
        # chain_track is STATEFUL (advances the loom via the execute-node
        # branch); this route is the catalog-existence fallback for
        # contexts without graph state.
        "chain_track": lambda a: (
            "chain_track advances the chain loom and needs the live engagement state — "
            "call it as a tool inside the engagement loop "
            "(template=..., action=start|confirm|dead, node=..., note=...)."
        ),
        # POC-backed exploit catalog (v3) — the verifier TAKES OVER: it
        # writes the folder (finding.md + exploit.yaml), runs the yaml
        # commands sequentially, and only then hands the loop back.
        # Verdict: CONFIRMED, or the FULL transcript + THREE options.
        "catalog_exploit": lambda a: catalog_exploit(
            a.get("engagement"),
            a.get("target"),
            a.get("vuln_class") or a.get("class"),
            a.get("title", ""),
            description=a.get("description", ""),
            commands=a.get("commands"),
            expected_result=a.get("expected_result", ""),
            poc=a.get("poc"),
            marker=a.get("marker", ""),
            guards=a.get("guards", ""),
            severity=a.get("severity", ""),
            cvss=a.get("cvss"),
            outcome=a.get("outcome", ""),
            action=a.get("action", ""),
            evidence_line=a.get("evidence_line", ""),
            control_commands=a.get("control_commands"),
            abandon=bool(a.get("abandon")),
            claim=bool(a.get("claim")),
            entry_id=a.get("entry_id", ""),
            config=config,
            yaml_path=a.get("yaml") or a.get("yaml_path") or "",
            name=a.get("name", ""),
            exp_id=a.get("exp_id", ""),
        ),
        # Note-taking
        "write_note": lambda a: write_note(
            a.get("content", ""),
            success=a.get("success", True),
            category=a.get("category", "general"),
            engagement=a.get("engagement"),
            config=config,
        ),
        # Web search & self-improvement
        "web_search": lambda a: _web_search(a.get("query", ""), int(a.get("max_results", 5))),
        "fetch_resource": lambda a: _fetch_resource(a.get("url", ""), a.get("save_to", "")),
        "web_fetch": lambda a: _web_fetch(a.get("url", ""), int(a.get("max_chars", 8000) or 8000)),
        "edit_skill": lambda a: _edit_skill(a.get("skill_name", ""), a.get("new_content", "")),
        "write_tool": lambda a: _write_tool(a.get("tool_name", ""), a.get("code", "")),
        "list_skills": lambda a: _list_skills(),
        "list_own_files": lambda a: _list_own_files(),
        "pip_install": lambda a: _pip_install(a.get("package", "")),
        # Background job management
        "job_status": lambda a: _job_status(a.get("job_id", "")),
        "job_wait": lambda a: _job_wait(a.get("job_id", ""), a.get("timeout", 60)),
        "job_output": lambda a: _job_output(a.get("job_id", "")),
        "job_list": lambda a: _job_list(),
        "job_cancel": lambda a: _job_cancel(a.get("job_id", "")),
        # Analysis & reporting
        "payload_generate": lambda a: _payload_gen(a.get("vuln_type", ""), a.get("framework", "")),
        "diff_response": lambda a: _diff_resp(
            a.get("baseline", ""), a.get("injected", ""), a.get("sensitivity", "medium")
        ),
        "rate_limit_check": lambda a: _rate_check(a.get("endpoint", "")),
        "rate_limit_all": lambda a: _rate_all(),
        "attack_tree": lambda a: _attack_tree(a.get("trace_json", "")),
        "generate_report": lambda a: _gen_report(
            a.get("engagement", ""), a.get("trace_json", ""), a.get("findings_json", "")
        ),
        "export_html": lambda a: _export_html(a.get("engagement", "")),
        "export_burp": lambda a: _export_burp(a.get("engagement", "")),
        # deploy_subagent is an ACTION, not a tool. If the AI accidentally uses
        # it as a tool_name, show EXACTLY how to fix it so it self-corrects.
        "deploy_subagent": lambda a: (
            "WRONG FORMAT. deploy_subagent is an ACTION type, not a tool_name.\n"
            'You used: {"action": "use_tool", "tool_name": "deploy_subagent", ...}\n'
            'USE INSTEAD: {"action": "deploy_subagent", "subagent_task": "your task", "thought": "..."}\n'
            "Separate multiple tasks with || for parallel execution.\n"
            'Example: {"action": "deploy_subagent", "subagent_task": "SQLi test on /login || XSS test on /search", "thought": "parallel attacks"}'
        ),
    }
    # Inject module tools dynamically
    for t_name, t_func in get_module_tools().items():  # module attr — patchable seam
        routes[t_name] = lambda a, f=t_func: f(**a)

    # Addon tools (suijin/addons/*/main.py — zero-boilerplate drops)
    try:
        from suijin.modules.addons.entry import get_addon_tools

        for t_name, t_func in get_addon_tools().items():
            routes.setdefault(t_name, lambda a, f=t_func: f(**(a or {})))
    except Exception:  # noqa: BLE001 — addons never break route building
        pass

    # Knowledge extras (B12/B18) + evidence (B13/B14/B15)
    try:
        from suijin.modules.knowledge.lib import advisor as _advisor
        from suijin.modules.tools.lib import evidence as _ev

        routes["cve_advise_tools"] = lambda a: _advisor.advise_tools(a.get("keyword", ""))
        routes["kb_freshness"] = lambda a: _advisor.kb_freshness()
        routes["evidence_capture"] = lambda a: (
            "sealed " + (_ev.capture(a, a.get("evidence_text", "")) or {}).get("chain_hash", "")[:16]
        )
        routes["evidence_verify"] = lambda a: (
            "CHAIN OK" if _ev.verify_chain()[0] else "CHAIN BROKEN: " + "; ".join(_ev.verify_chain()[1][:3])
        )
        routes["finding_dedup"] = lambda a: (
            f"{len(_ev.dedup(a.get('findings', [])))} unique of {len(a.get('findings', []))}"
        )
        routes["attack_paths"] = lambda a: _ev.score_paths(a.get("findings", []))
    except Exception:  # noqa: BLE001
        pass

    # Fireteam status (v5.1): poll background specialist teams
    try:
        from suijin.modules.agent.lib.nodes.subagent_node import fireteam_status

        routes["fireteam_status"] = lambda a: fireteam_status()
    except Exception:  # noqa: BLE001
        pass

    # Recipes (A3): named multi-tool macros
    try:
        from suijin.modules.tools.lib import recipes as _recipes

        routes["recipe_run"] = lambda a: _recipes.recipe_run(a.get("name", ""), a.get("target", ""), route_tool)
        routes["recipe_list"] = lambda a: _recipes.recipe_list()
        routes["recipe_define"] = lambda a: _recipes.recipe_define(a.get("name", ""), a.get("steps_json", ""))
    except Exception:  # noqa: BLE001 — recipes never break route building
        pass

    return routes


def list_route_tools():
    """Return the names of every dispatchable tool (explicit + module tools)."""
    return sorted(_routes_for(None).keys())


def route_capabilities() -> dict:
    """What the route table can decide availability FROM: the candidate
    names, each tool's declared check command, and its declared platforms.

    The checks/platforms come from pack manifests (`availability` and
    `platforms` keys); a core route with no declaring pack has no check
    (nothing to prove) and no platform restriction. Consumed by
    `capability.available_tools` through the prompt's context builder.
    """
    from suijin.modules.loader import discover_modules, get_loaded_modules

    candidates = list_route_tools()
    checks: dict[str, str] = {}
    platforms: dict[str, list[str]] = {}
    discover_modules()  # idempotent scan; pre-boot callers get the real table
    for _pack, mod in (get_loaded_modules() or {}).items():
        manifest = mod.get("manifest") or {}
        plats = [str(p) for p in (manifest.get("platforms") or [])]
        for tool_name, entry in (manifest.get("availability") or {}).items():
            if isinstance(entry, dict) and str(entry.get("check") or "").strip():
                checks[tool_name] = str(entry["check"]).strip()
        if plats:
            for tool_name in manifest.get("tools") or {}:
                platforms.setdefault(tool_name, plats)
    return {"candidates": candidates, "checks": checks, "platforms": platforms}


def available_route_tools(ctx) -> list[str]:
    """The tools THIS agent may call right now: the route table narrowed by
    `capability.available_tools` (the one source of truth the prompt
    builder also reads). The route table stays the executor's answer for
    names; capability decides which of them this context can use."""
    from suijin.server.tools.lib import capability

    return [t for t in capability.available_tools(ctx) if t in _routes_for(None)]


# ── Self-healing execution (transient failures only) ──────────────────
# Network-shaped failures (timeouts, connection resets, DNS blips) get a
# short backoff retry — the same call, unchanged: these errors are
# environmental, not behavioral. Everything else (bad args, auth, logic)
# returns immediately so the agent can adjust on its next turn — blindly
# retrying a logical error would just burn the engagement clock.
_TRANSIENT_MARKERS = (
    "timeout",
    "timed out",
    "connection",
    "connectionerror",
    "connection reset",
    "temporarily unavailable",
    "rate limited by provider",
    "502",
    "503",
    "504",
)
_RETRY_BACKOFF_S = (1.0, 3.0)  # two retries max, then report


def _is_transient(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(m in text for m in _TRANSIENT_MARKERS)


def _execute_with_healing(fn, args: dict, tool_name: str):
    """Run a tool route with transient-failure retry. Never raises."""
    import time as _time

    attempts = 1 + len(_RETRY_BACKOFF_S)
    for i in range(attempts):
        try:
            return fn(args)
        except Exception as e:
            transient = _is_transient(e)
            if not transient or i == attempts - 1:
                label = "transient failure persisted" if transient else "error"
                return f"Tool Error ({tool_name}): {e} [{label}, attempt {i + 1}/{attempts}]"
            _time.sleep(_RETRY_BACKOFF_S[i])
    return f"Tool Error ({tool_name}): unreachable"


# ── fetch_authorization_page idempotency (field report 2026-09-30) ──────
# The anti-repeat law below only counts FAILING calls. This tool returns
# HTTP 200 even when the page says nothing new, so a small model re-called
# it 8 times in a row, each a "success". One fetch per target is the whole
# point of the tool — the second call gets a DIRECTIVE, not another fetch.
_FETCHED_AUTH_TARGETS: set[str] = set()


def _fetch_auth_page(target, url):
    from suijin.modules.ops.lib.authorizations import fetch_page

    # Engagement-scoped (audit 2026-12-02): "already fetched" was true for the
    # whole process, so a second engagement was told to search a history that
    # belonged to someone else.
    _key = scoped_key(str(target or url or "").strip().lower())
    if _key and _key in _FETCHED_AUTH_TARGETS:
        return (
            "ALREADY FETCHED — the authorization page for this target was retrieved "
            "earlier in this engagement and its content is already in your context "
            "(search your own history before asking again). Do NOT call this tool "
            "again for this target. Begin recon now: http_request against the "
            "target's root and robots.txt, then js_bundle_analyze on JS-heavy pages."
        )
    out = fetch_page(target, url)
    if _key and not str(out).startswith(("Error", "Tool Error")):
        _FETCHED_AUTH_TARGETS.add(_key)
    return out


def reset_fetched_auth_pages() -> None:
    """Engagement scope: a new engagement re-fetches legitimately."""
    _prefix = f"{get_scope()}|"
    for _k in [k for k in _FETCHED_AUTH_TARGETS if k.startswith(_prefix)]:
        _FETCHED_AUTH_TARGETS.discard(_k)


# ── H3: dispatch-layer anti-repeat ─────────────────────────────────────
# Field trace: ONE identical failing http_request repeated 80 times across
# 9.5 hours. Prompts are suggestions; this is a law. Key = (tool, canonical
# args); 3 consecutive failures of the SAME call hard-block with the last
# error + alternatives. Different args (payload iteration) always allowed;
# any success clears the counter. Env kill switch: SUIJIN_REPEAT_GUARD=0.

_REPEAT_STATE = {"fails": {}, "last_error": {}, "blocked": 0}


def reset_repeat_state() -> None:
    """Engagement scope: repeat-guard counters from a previous run made
    the first repeated tool of the next run read as a repeat offender."""
    _REPEAT_STATE["fails"].clear()
    _REPEAT_STATE["last_error"].clear()
    _REPEAT_STATE["blocked"] = 0


_REPEAT_LIMIT = 3
_FAILURE_PREFIXES = ("Error:", "Tool Error", "Tool error", "HTTP Error:", "Execution Fault:")

_TOOL_ALTERNATIVES = {
    "http_request": ("execute_terminal (curl with flags)", "mcp_browser_goto (JS-heavy pages)"),
    "bypass_403": ("http_request (manual variant crafting)",),
    "execute_terminal": ("http_request (raw HTTP)", "recon_chain (chained recon)"),
    "nmap": ("execute_terminal (nmap direct, background it)", "tcp_scan (port sweep)"),
    "search_kb": ("web_search", "search_cve"),
    "search_cve": ("search_kb (offline technique docs)", "web_search"),
}


def _repeat_key(tool_name, args) -> str:
    import hashlib
    import json as _json

    try:
        canon = _json.dumps(args or {}, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 — unserializable args fall back to repr
        canon = repr(args)
    # SCOPE IN THE KEY (audit 2026-12-02): one agent's three failures used to
    # block the identical call for every other agent in the process.
    return hashlib.sha1(f"{get_scope()}|{tool_name}|{canon}".encode()).hexdigest()[:16]


def _repeat_guard_check(tool_name, args) -> str | None:
    import os

    if os.environ.get("SUIJIN_REPEAT_GUARD") == "0":
        return None
    key = _repeat_key(tool_name, args)
    fails = _REPEAT_STATE["fails"].get(key, 0)
    if fails < _REPEAT_LIMIT:
        return None
    alts = _TOOL_ALTERNATIVES.get(tool_name) or _two_alternatives(tool_name)
    return (
        f"BLOCKED: this EXACT call has failed {fails} times in a row "
        f"(last error: {_REPEAT_STATE['last_error'].get(key, '?')[:200]}). "
        "Repeating identical failing calls is a dead end — the guard will keep blocking it. "
        f"Change the arguments/approach, or use: {'; '.join(alts)}. "
        "If you believe this is a harness bug, ask_operator."
    )


def _two_alternatives(tool_name: str) -> tuple[str, str]:
    import difflib

    pool = ["http_request", "execute_terminal", "search_kb", "check_knowledge", "web_search", "job_list"]
    close = [t for t in difflib.get_close_matches(tool_name, pool, n=3, cutoff=0.3) if t != tool_name]
    rest = [t for t in pool if t != tool_name and t not in close]
    picks = (close + rest)[:2]
    return (picks[0] if picks else "ask_operator", picks[1] if len(picks) > 1 else "ask_operator")


def _repeat_guard_record(tool_name, args, result: str) -> None:
    import os

    if os.environ.get("SUIJIN_REPEAT_GUARD") == "0":
        return
    key = _repeat_key(tool_name, args)
    failed = str(result or "").startswith(_FAILURE_PREFIXES)
    if failed:
        _REPEAT_STATE["fails"][key] = _REPEAT_STATE["fails"].get(key, 0) + 1
        _REPEAT_STATE["last_error"][key] = str(result)[:300]
        if len(_REPEAT_STATE["fails"]) > 200:  # bound memory on long engagements
            _REPEAT_STATE["fails"].clear()
            _REPEAT_STATE["last_error"].clear()
    else:
        _REPEAT_STATE["fails"].pop(key, None)
        _REPEAT_STATE["last_error"].pop(key, None)


def reset_repeat_guard() -> None:
    """Test/operator seam: clear the repeat ledger."""
    _REPEAT_STATE["fails"].clear()
    _REPEAT_STATE["last_error"].clear()


def _with_error_hints(tool_name: str, result: str) -> str:
    """Enrich tool errors with fix hints — every error tells the agent
    WHAT to do differently, not just what went wrong."""
    result = str(result)
    if not result.startswith("Error"):
        return result

    hints = {
        "empty message": "Put the message in the 'message' argument, not the thought field.",
        "not found": "Check the file path — use write_file first if you need to create it.",
        "timeout": "Increase the timeout arg, or run in background with job_start.",
        "cors": "Use smart_fetch instead — it automatically falls back to curl.",
        "loopback": "Add allow_internal=true for loopback targets.",
        "unexpected keyword": "Check help('" + tool_name + "') for the correct argument names.",
        "refused": "The target may be down or the port is wrong. Try http_request to verify.",
    }
    for pattern, hint in hints.items():
        if pattern.lower() in result.lower():
            return result + "\n  FIX: " + hint

    return result


def route_tool(tool_name, args, config):
    # the vulnerability-reporting tool (see the dispatch table) —
    # imported lazily so the intel graph import above stays untouched
    global _vuln_report, _auth_diff_fn, _browser_client, _mark_dead_fn
    if _mark_dead_fn is None:
        from suijin.server.tools.lib.dead_regions import record_dead_region as _md

        _mark_dead_fn = _md
    if _browser_client is None:
        from suijin.server.browser_daemon import BrowserClient as _BC

        _browser_client = _BC
    if _vuln_report is None:
        from suijin.server.tools.lib.findings import report_vuln_finding as _vr

        _vuln_report = _vr
    if _auth_diff_fn is None:
        from suijin.server.tools.lib.auth_diff import auth_diff as _ad

        _auth_diff_fn = _ad

    # TOOL CONTRACTS (2026-10-18): validate args against the schema
    # before routing — the model gets a CLEAR error ("Argument 'compare'
    # must be an object/dict") instead of a deep AttributeError three
    # layers into business logic. Uncontracted tools pass through.
    try:
        from suijin.modules.tools.lib.tool_contracts import validate as _contract_validate

        _err = _contract_validate(str(tool_name or ""), dict(args or {}))
        if _err:
            return f"Error: {_err}"
    except Exception:
        pass  # contracts must never break routing
    if args is None:
        args = {}
    # META-KWARG STRIP (2026-10-10, reddit run): the model sometimes passes
    # thought=/reasoning= as tool arguments — they're metadata, not tool
    # inputs. Strip them before routing so they can't cause TypeErrors.
    _META_KWARGS = {"thought", "reasoning", "completion_reason", "chain_context", "_comment"}
    if isinstance(args, dict) and any(k in _META_KWARGS for k in args):
        args = {k: v for k, v in args.items() if k not in _META_KWARGS}

    # ARGUMENT NORMALIZATION (2026-10-10, the Kali userland): consistent
    # names. ONLY for tools whose dispatch lambda explicitly reads a.get(url)
    # — tools that natively take target/endpoint are left alone.
    _URL_TOOLS = frozenset(
        [
            "api_discover",
            "smart_fetch",
            "response_diff",
            "auth_forge",
            "graphql_attack",
            "header_enforce",
            "origin_confuse",
            "param_pollute",
            "race_test",
            "http_request",
            "bypass_403",
            "crawl",
            "inject_probe",
            "dispatch_testers",
            "js_bundle_analyze",
            "http_replay",
        ]
    )
    if isinstance(args, dict) and tool_name in _URL_TOOLS:
        for _alias in ("target", "endpoint"):
            if _alias in args and "url" not in args:
                args["url"] = args.pop(_alias)

    # ACTION CACHE (fixes 56 repeated identical calls): if the same
    # tool+args was called recently, return the cached result with a
    # hint. The agent can force re-execution with _force=True.
    if isinstance(args, dict) and args.get("_force"):
        # ROUTING FLAG, NOT A TOOL ARG: consume it here — forwarding it
        # made every POC-verifier command die with "execute_terminal()
        # got an unexpected keyword argument '_force'" (the EXP-003
        # six-iteration loop, field 2026-10-26). Args reach the tool as
        # kwargs; control flags must never ride along.
        with contextlib.suppress(Exception):
            args = {k: v for k, v in args.items() if k != "_force"}
    elif isinstance(args, dict) and tool_name not in {"catalog_exploit", "write_file", "apply_patch", "execute_terminal"}:
        with contextlib.suppress(Exception):
            from suijin.modules.tools.lib.ux_tools import cache_check

            _cached = cache_check(tool_name, dict(args))
            if _cached:
                return _cached

    result = None  # for the cache record below
    routes = _routes_for(config)

    # Safety-mode backstop (mode_hitl / mode_guardrail). HONEST SCOPE (audit
    # 2026-12-02): the gate reads its flags from the `config` argument, so it
    # only applies on paths that pass the live config — the engagement graph
    # does, the swarm worker and the chat tool door pass {}. Operator ruling
    # 2026-12-02: no command restrictions are added for now; this comment says
    # so instead of claiming an impossible-to-bypass gate.
    blocked = check_mode_restrictions(tool_name, args, config)
    if blocked:
        return blocked

    # Guardrail-grade file perms (perms.deny_files, 2026-09-12): refuses
    # the ORDINARY leak path (a tool argument naming a denied file).
    # Guardrail, not sandbox — see tools/lib/perms.py for the boundary.
    from suijin.modules.tools.lib.perms import check_perms

    denied = check_perms(tool_name, args, config)
    if denied:
        return denied

    # Engagement policy (suijin/policy.json): blocked tools/args and
    # out-of-scope targets. Opt-in — the default policy allows local ranges.
    from suijin.modules.ops.lib.governance import check_policy

    allowed, reason = check_policy(tool_name, args)
    if not allowed:
        return reason

    # CAPABILITY GATE (operator 2026-12-15): a routed tool whose declared
    # check fails on this host is refused with its install story instead of
    # dying inside a subprocess. Same source of truth as the prompt builder
    # (capability.available_tools), so the model is never told about a tool
    # it does not have and never has one it was not told about. Placed AFTER
    # mode/perms/policy so those keep their own, more specific messages.
    if tool_name in routes:
        with contextlib.suppress(Exception):
            from suijin.server.tools.lib import capability

            ctx = capability.host_context(
                candidates=[tool_name],
                checks=route_capabilities()["checks"],
                platforms=route_capabilities()["platforms"],
                policy=dict(config or {}),
            )
            if tool_name not in capability.available_tools(ctx):
                from suijin.modules.tools.lib.availability import install_hint, tool_dependencies

                deps = tool_dependencies().get(tool_name) or []
                hints = "; ".join(f"{b}: {install_hint(b)}" for b in deps)
                return (
                    f"Error: {tool_name} is not available on this host"
                    + (f" (needs {', '.join(deps)})" if deps else "")
                    + (f" — install: {hints}" if hints else "")
                    + " because its check failed; use ensure_tools or the execute_terminal equivalents."
                )


    # Track recon actions (for informational purposes only)
    RECON_TOOLS = {
        "execute_terminal",
        "http_request",
        "search_cve",
        "search_kb",
        "read_file",
        "check_knowledge",
    }
    if tool_name in RECON_TOOLS:
        from suijin.modules.platform.lib.runtime import _recon_state

        _recon_state["exploration_count"] = _recon_state.get("exploration_count", 0) + 1

    if tool_name in routes:
        blocked_repeat = _repeat_guard_check(tool_name, args)
        if blocked_repeat:
            _REPEAT_STATE["blocked"] += 1
            return blocked_repeat
        result = _execute_with_healing(routes[tool_name], args, tool_name)
        _repeat_guard_record(tool_name, args, result)
        # ACTION CACHE: record for future dedup. Mutation tools are exempt —
        # a cached verdict/write would make "edit the yaml and call again"
        # lie (the path is the same; the file contents changed).
        if tool_name not in {"catalog_exploit", "write_file", "apply_patch", "execute_terminal"}:
            with contextlib.suppress(Exception):
                from suijin.modules.tools.lib.ux_tools import cache_record

                cache_record(tool_name, dict(args), result)
        return _with_fallback_hint(tool_name, _with_error_hints(tool_name, _with_install_hint(tool_name, result)))
    # ── CUSTOM TOOL FALLBACK (2026-10-10) ────────────────────────────
    # The agent names a tool that doesn't exist → instead of dead-ending,
    # offer: (1) close matches, (2) compose it from the primitives it has.
    # The model is ADVERSARIAL and CREATIVE — it needs tools that don't
    # exist yet. The answer isn't "no", it's "here's how to build it."
    import difflib

    close = difflib.get_close_matches(tool_name, list(routes), n=3, cutoff=0.6)
    suggest = f" Closest: {', '.join(close)}." if close else ""
    return (
        f"TOOL NOT FOUND: {tool_name}.{suggest} "
        "BUILD IT YOURSELF — you have the primitives:\n"
        "  • code_harness: write and RUN custom code (python/bash/php/js/go) with "
        "auto-retry on failures — this IS your custom tool\n"
        "  • execute_terminal: any CLI tool on the system\n"
        "  • mcp_browser_exec: arbitrary JavaScript in the live browser\n"
        "  • http_request: raw HTTP with full control\n"
        "  • write_file + execute_terminal: write a script, then run it\n"
        f"\nIf you need '{tool_name}' repeatedly, write it ONCE with write_file "
        "as a reusable script, then call it via execute_terminal. "
        "Do NOT guess tool names again."
    )


def get_tool_catalog():
    """Return a formatted catalog of ALL available tools for the AI's system prompt.

    Memoized per pack-scan generation (audit 2026-12-02). The old tail called
    back into this function through the budget line and recursed until
    RecursionError, which the suppression hid.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("SUIJIN_NO_CATALOG_CACHE"):
        return _build_catalog()
    with contextlib.suppress(Exception):
        from suijin.modules.loader import generation as _loader_generation

        if _CATALOG_CACHE.gen == _loader_generation() and _CATALOG_CACHE.text:
            return _CATALOG_CACHE.text
    text = _build_catalog()
    with contextlib.suppress(Exception):
        from suijin.modules.loader import generation as _loader_generation

        _CATALOG_CACHE.gen = _loader_generation()
        _CATALOG_CACHE.text = text
    return text


def _build_catalog():
    """Build the catalog text (no cache, no recursion)."""
    catalog = ""

    # PHANTOM TOOL MARKING (operator 2026-11-07: "why does AI think it
    # has tools that it doesn't"): tools whose binary deps are missing
    # on THIS host are listed as unavailable with their deps — the model
    # sees them and skips them instead of calling and getting the NOT
    # FOUND lecture. Inside a kali sandbox these same tools list as
    # available: the check is host-context-aware.
    with contextlib.suppress(Exception):
        from suijin.modules.tools.lib.availability import missing_binaries

        miss = missing_binaries()
        if miss:
            lines = [f"- **{t}** — unavailable (missing: {', '.join(d[:3])})" for t, d in sorted(miss.items())[:25]]
            catalog += (
                "## UNAVAILABLE ON THIS HOST (do NOT call these — deps missing)\n"
                + "\n".join(lines)
                + "\n\nIf you need one of these capabilities, build it yourself with "
                "code_harness/execute_terminal, or note the gap and move on.\n\n"
            )

    # ── MUST-USE TOOLS (these are NOT optional) ─────────────────────
    # Catalog diet: per-tool ```json blocks are kept ONLY for the four
    # mandatory doctrine tools — every other tool's args are already in
    # the complete registry rendering at the bottom, so examples here
    # were pure duplicate tokens.
    catalog += """## HOW TO CALL ANY TOOL (read this first)
Every tool below is called the same way — one JSON object per decision:
  {"action": "use_tool", "tool_name": "<name>", "args": {"<arg>": "<value>", ...}, "thought": "..."}
Tool names and their arguments are listed in ALL AVAILABLE TOOLS. Copy arg names exactly.

## Core cadence
- **write_note** after every action — categories: recon, exploit, cve, blocked, finding, progress, complete. Your journal feeds the report.
- **check_knowledge** before payload attempts; **record_finding** for WAF rules, blocks and dead ends; **catalog_exploit** to prove a finding; **generate_report** at the end.
- **export_html / export_burp** — deliverable formats from the same trail.
- **catalog_exploit** — prove a finding with one yaml + one call. Write `exploit.yaml` FIRST:
  ```yaml
  name: BOLA on /api/v2/users/1
  class: idor
  target: https://host
  cvss: 7.5
  description: |
    GET /api/v2/users/1 without auth returns the admin record.
    The endpoint trusts the caller and skips the session check, so any visitor reads the admin profile.
    Impact: admin data exposure and admin-role actions reachable by an unauthenticated attacker.
  commands:
    - 'curl -si https://host/api/v2/users/1'
  Expected_result: '"role":"admin"'
  ```
  Then call `{"tool": "catalog_exploit", "args": {"yaml": "tmp/exp-002.yaml"}}`. It runs the yaml and answers **SUCCESS or NO**. On NO, read the output, edit the yaml, call again with the same `exp_id`. No marker invention, no scripts required. A shell `echo` cannot satisfy the marker.

## Core Tools (args in the ALL AVAILABLE TOOLS registry below)
- **execute_terminal** — Run ANY shell command. Use this for CLI tools: nmap, gobuster, ffuf, nikto, sqlmap, hydra, john, enum4linux, dirb, masscan, and any other pentesting tool installed on the system. Prefer dedicated CLI tools over raw curl/http_request for scanning and brute-forcing. SCRATCH FILES: write them under your workspace home ($HOME/tmp, also $TMPDIR) — NEVER hardcode /tmp: concurrent engagements on this machine SHARE /tmp, and a peer's downloaded artifact greps as YOUR finding. Before claiming any secret found in a scratch file, verify it appears on YOUR target's own pages.
- **mcp_browser_net_start / mcp_browser_requests** — THE API DISCOVERY COMBO: start capture, navigate and interact, then read every request/response the page made (with bodies). You see the internal API calls the frontend makes — endpoints, tokens, headers the JS adds. Use this BEFORE probing blind: the page tells you what to test. Ad/tracker hosts are filtered from the default read (a SPA fires hundreds); pass filter='<domain substring>' to focus (filter='api' or the target domain), include_ads=true to see trackers, and offset/limit to page. Re-reading the same page returns FRESH traffic — each read is current, never a stale replay.
- **mcp_browser_intercept** — Block or modify requests in-flight: strip security headers, block analytics, redirect to your test server, test CSP bypasses. The request never reaches the server unless you allow it.
- **mcp_browser_cookies / mcp_browser_storage** — Read and manipulate the session: cookies per domain, localStorage/sessionStorage tokens. Check what auth state the page holds — CSRF tokens, session IDs, API keys in storage.
- **mcp_browser_shadow** — Shadow-DOM-aware element interaction: pierces ALL shadow roots automatically. Use when mcp_browser_click misses elements inside custom web components.
- **mcp_browser_console** — Read the page's JS console output: errors reveal internal service names, stack traces with source paths, deprecated API warnings, debug logging left in production.
- **mcp_browser_tab_open / tab_switch** — Multi-tab testing: window.open scenarios, OAuth redirect flows (watch the popup get redirected), cross-tab state.
- **mcp_browser_auth_save / auth_restore** — Login once (e.g. via mcp_browser_goto + type + click), save the auth state, restore it on any future page. Test authenticated endpoints without re-logging in.
- **mcp_browser_fingerprint** — Quick page assessment: what frameworks are active, what storage exists, CSP, WebSocket/fetch availability.
- **http_request** — Raw HTTP requests with full browser emulation. Use for manual web testing, not for scanning (use gobuster/nmap via execute_terminal instead).
- **skill_search** / **skill_load** — The methodology library (125 WSTG + 16 attack methodologies): search by class/technique ('sqli', 'jwt', 'upload') then load the full testing guide. USE BEFORE attacking a new class — the WSTG test cases are the industry standard checklist. skill_search() with no args shows the library summary.
- **dispatch_testers** — THE one-call vulnerability dispatch: pass a URL (optionally method/params/body_fields) and it selects the right tester lanes using the pattern table (numeric IDs → idor+authz; financial fields → business-logic; url params → ssrf; POST bodies → mass-assignment+injection; free-text → SQLi+XSS+SSTI floor). Returns ready-to-fire deploy_subagent tasks with doctrine attached. THE way to test a discovered endpoint.
- **select_lanes** — The lane selection table as a query: same inputs as dispatch_testers, returns which lanes would be selected and why (for planning without dispatching).
- **proxy_capture** — Boot a capture proxy: your browser's traffic feeds the web_session cross-credential model automatically. Then web_session(action=summary) shows the IDOR worklist, then dispatch_testers analyzes it.
- **crawl** — Autonomous surface discovery: BFS over mcp_playwright, discovers pages/forms/links, feeds everything into the session model. After crawling, check web_session then dispatch_testers.
- **sqlmap_scan** — After inject_probe confirms SQLi on a parameter, hand off to sqlmap with the EXACT URL + parameter + session cookies. sqlmap --url='<url>' --cookie='<from session>' --batch --level=3 automates extraction. The probe gives you the injection point; sqlmap does the data dump.
- **nuclei_scan** — After recon discovers hosts/services, run nuclei against them for known CVEs. Feed it the discovered URLs from the target board.
- **bypass_403** — The 403 breaker: one call fires ~24 bypass variants (path normalization, X-Original-URL/XFF headers, method overrides, path-as-param) through http_request with pacing. Call it whenever a promising path 403s; the verdict table shows which variant got through.
- **http_replay** — THE governed send path for testing: payloads travel as DATA. Replay a stored request_id or inline spec through 15 mutation ops (add-query enables HPP, body-set-field dot-paths, set-method/target...) + 12 composable codecs (tab = WAF-evasion %09 spaces, url-double, base64, hex, html-dec, unicode...). `compare:{mutations,credential}` returns baseline + exploit + structured DIFF in ONE call — the 3-gate protocol (no measurable difference = NOT a finding). `credential:'name'` swaps auth wholesale (the IDOR/vertical-authz primitive). `sweep:{op,field,values}` tests ≤50 values paced. Every result carries a curl equivalent + DBMS error signatures. http_replay_raw sends VERBATIM bytes (smuggling/desync).
- **register_credential** / **list_credentials** — Named credential sets (auth headers + cookies) captured from logins you hold; the swap substrate for access-control replay.
- **web_session** — The cross-credential session model, built AUTOMATICALLY from every governed send: the access-control worklist (endpoint shapes reached by 2+ credentials, ID fields differing per credential — the IDOR substrate with the exact replay to fire) + hidden params (request fields the UI never exposed — mass-assignment targets). Role cycling: register credentials, replay the same surfaces as each, then action=summary.
- **mesh_send** — Speak on the swarm's private mesh (`to` an agent id / "leader-agent" / "swarm" broadcast, or to: "target" for the leaders' target-folder channel — leader + mesh_external only). Messages are stored in YOUR folder and delivered to the recipient's; no shared pool, nothing crosses folders. The recipient drains when next live.
- **mesh_inbox** — Your own received mesh mail (`thread` optional; lists threads first). Only your folder is ever readable here.
- **mesh_read** — Leader only, with the mesh_supervisor grant: read an agent's thread. Every read is audited.
- **memory_recall** — The engagement memory (the librarian): every credential, leak, foothold, confirmed exploit, admin/upload surface and error oracle the run has observed, deduped — plus the latest condensed digest. Relevant entries surface automatically when you touch a matching target; call this when you need the FULL ledger or a filtered slice (`query` matches kind/value/where, `limit` up to 30).
- **coverage_check** — The coverage ledger: mark (asset × vuln-class) cells tested_vulnerable / tested_not_vulnerable (EVIDENCE REQUIRED — a note without a sent request is a FALSE record that hides real vulnerabilities) / not_applicable; record wide notes (origin-wide facts, once — never re-derive JWT crypto per endpoint); action=untested lists your priority gaps. The completion gate READS this — closure is refused while cells remain.
- **tool_search** — Keyword search over ALL routed tools: name + one-line description + the usage doc when a contract exists. Use when the catalog line you need isn't in view or you only remember the CONCEPT ('csrf', 'race', 'screenshot').
- **csrf_extract** — Fetch a token-bearing page and get the FRESH CSRF token back as a ready http_replay mutation (set-body-field / set-header / set-cookie). Use before EVERY stateful authenticated request — tokens are single-use.
- **ssrf_listener** — Out-of-band evidence collector: starts a callback HTTP listener; every hit (SSRF, blind XSS, webhook) is logged with timestamp+path+source IP as engagement evidence. action=start|hits|stop. The hit log IS the finding's proof.
- **ensure_tools** — Idempotent toolchain self-provisioning: verifies the named recon binaries exist, installs only missing ones (max 3/call). Never reinstalls. The unblock-when-binary-missing move before falling back.
- **url_dedup** — Collapse a URL flood into templates (numeric/opaque ids collapsed, first K per template kept). Run crawl output through this BEFORE reading it — 800 urls become ~12 groups.
- **url_rewrite** — qsreplace: set every query param value to one value (default FUZZ) — the fuzzing-ready URL list in one call.
- **url_merge** — anew: append only NEW lines to a file (append-only dedupe) — accumulate URL lists across recon steps without duplicates.
- **surface_expand** — Sibling-endpoint enumeration: given a pattern URL ({name} placeholder or a known route's parent), probes the candidate siblings (portal nouns + derived forms .json/.bak/_x) through the governed engine; returns what EXISTS. The missed-pivot fix: a router accepting arbitrary names is an enumeration invitation.
- **inject_probe** — The evidence engine, NEVER an oracle: fires curated batteries (xss tag-survival + 20 weaponized payloads with sink-context classification; ssti 9-syntax product-discriminators — product-present + literal-absent = evaluated; cmd closed id/ver set; sqli DBMS error fingerprints + boolean pairs against a MEASURED noise floor; lfi file-signatures × 11 traversal shapes verbatim) and returns FACTS — surviving tags, reflection context, block signals ('WAF-blocked is NOT safe — escalate'), not_tested receipts. You craft the real exploit from the facts; confirm via catalog_exploit.
- **adjust_config** — Tune YOUR OWN run: no args shows the effective config; with args adjusts allowlisted keys (posture, temperature, max_tokens_per_request, provider, fallback_providers, model ids) — changes go LIVE on the next turn/call. Use it when the situation changes: provider dying (switch provider / extend fallback chain), recon exhausted (posture), responses truncated (max_tokens). Cost caps, stealth, safety modes, and scope are operator-only.
- **payload_mutate** — Evasion variants for a blocked payload: pass the payload (+ the blocked response) → ranked variants (case-rotation, inline comments, URL/double-URL/unicode encoding, whitespace, null-terminate) with family-escalation advice (reflected → blind → time-based → OOB). Fire variants one per request. THE answer to 'the payload worked manually but the WAF ate it'.
- **race_test** — TOCTOU/race condition testing: fires N concurrent requests and diffs responses. Detects state races, rate-limit bypasses, oversell conditions. Args: url, method, payload, count (2-20), delay_ms. THE tool for testing payment flows, inventory, voting — anywhere concurrent access matters.
- **cred_matrix** — Systematic IDOR detection: tests every credential against every object, reports cross-access. Args: objects (list of URLs/IDs), credentials (list of auth header dicts). The two-account privilege escalation finder.
- **api_discover** — THE UNDERSTAND TOOL: one call that navigates, starts network capture, optionally clicks interactive elements (AI decides), stops capture, and returns ALL discovered endpoints + configs + scripts + auth mechanisms as structured JSON. Use this BEFORE manually probing. Set click=False on pages with destructive actions.
- **dom_recon** — One comprehensive DOM scan: all forms (fields + hidden inputs + CSRF tokens), all scripts (src + inline configs), interesting links, iframes, security metas. Replaces the snapshot→extract→parse cycle.
- **smart_fetch** — Fetch with automatic CORS fallback: tries in-page fetch (with cookies), falls back to curl if CORS-blocked. The agent never burns turns discovering CORS.
- **jwt_decode** — Decode a JWT: header, payload, human-readable claims (expiry, role, user_id marked). Use BEFORE auth_forge to understand the token first.
- **response_diff** — Fetch two URLs (or same URL with different bodies/auth) and diff status + headers + body. The A/B testing tool for auth bypass, IDOR, and feature-flag testing.
- **collect_all** — Returns ALL finished background jobs + fireteam results + mesh notifications in one call. No more job_output polling.
- **auth_forge** — Systematically modify a JWT (role→admin, user_id→1, expiry→+1year, alg→HS256, signature→removed) and test each variant against the target. Reports which forgeries are accepted. THE privilege escalation finder.
- **param_pollute** — Parameter manipulation: array wrapping, type confusion, null injection, encoding attacks, MongoDB operators. Tests parameter handling edge cases systematically.
- **graphql_attack** — Full GraphQL battery: introspection, depth attack, alias attack, batching attack, field suggestions. One call for the entire GraphQL attack surface.
- **mass_assign** — Send known-good fields PLUS privileged fields (role, admin, price_override, tenant_id). Reports which are accepted. THE mass assignment finder.
- **header_enforce** — Test which security headers (CSP, XFO, CORS, HSTS) are actually enforced vs just present. Includes clickjacking check.
- **origin_confuse** — Test CORS from multiple origins (evil.example, null, subdomain), WebSocket origin validation. THE origin confusion finder.
- **code_harness** — The exploit dev loop: write→run→triage→fix in a per-attempt sandbox. Args: goal, language (python/bash/php/go/js...), code, run_cmd ('{file}' placeholder), success_regex, fail_regex, timeout_s, max_cycles. Python gets mechanical fixes (auto pip-install, syntax catch). VERDICT: PASS is your EVIDENCE — record_finding on a code-based exploit claim REQUIRES a harness PASS in the same engagement; anything else is an unverified claim.
- **read_file** — Read any file on the system.
- **write_file** — Write files (scripts, payloads, notes). Defaults to suijin_agent/ for relative paths.
"""

    # Knowledge base — feature-gated: only advertised when the operator has
    # built it with `suijin pull kb`. Otherwise listed as disabled below.
    from suijin.modules.knowledge.lib.kb import kb_status

    _kb = kb_status()
    if _kb:
        per = ", ".join(f"{k} {v:,}" for k, v in sorted(_kb.get("per_source", {}).items()))
        catalog += f"""- **search_kb** — Full-text search the local knowledge base ({_kb["docs"]:,} docs: {per}). BM25-ranked results with snippets. Optional `source:<name>` filter (e.g. keyword "source:gtfobins awk sudo") and `limit` 1-20 (default 5). Prefer this over web_search for technique/payload/wordlist lookups — it is faster and offline.
- **suggest_exploit** — Offline exploit leads for a fingerprinted service: exact GTFOBins binary page + HackTricks + PayloadsAllTheThings hits. Run right after nmap/whatweb; follow with search_cve for exact-version CVEs.
- **find_wordlist** — Find SecLists wordlists by keyword AND materialize them into suijin_agent/wordlists/ for ffuf/gobuster/hydra.
- **extract_payloads** — Pull runnable code blocks from matching KB docs into suijin_agent/payloads/. Review before running.
- **kb_stats** — Knowledge base inventory: per-source doc counts, build age, failed sources.
"""

    catalog += """- **wordlist_tool** — Merge / dedupe / length-filter wordlists into suijin_agent/wordlists/.
- **mine_failures** — Cluster the failure DB so you never repeat a blocked technique/target combo.
- **anonymize_report** — Scrub IPs/emails/tokens/keys from a report file into suijin_agent/reports/anonymized/ before sharing.
- **apply_patch** — Patch vulnerabilities in the target lab application.
- **claim_flag** — Signal objective complete (args: flag).
- **recon_chain** — One-call recon: nmap scan + service fingerprint + version-based CVE lookup.

## Metasploit
- **msf_check** — Verify Metasploit availability.
- **msf_command** — Run raw msfconsole commands.
- **msf_run** — Execute exploit/auxiliary/post modules.
- **msf_sessions** — Manage sessions.

## Intelligence
- **search_cve** — Query NVD for CVEs by software+version.
- **check_knowledge** — Query the knowledge graph before generating payloads.
- **record_finding** — Persist verified findings.
- **write_note** — Log engagement progress (MANDATORY cadence — see top).

## Creative Freedom Tools
- **web_search** — Search the internet for exploit techniques, CVE details, documentation.
- **pip_install** — Install Python packages the agent needs (requests, pwntools, etc).
- **edit_skill** — Improve your own hacking methodology by editing skill prompts.
- **write_tool** — Create new Python tools to extend your capabilities.
- **list_skills** — See all attack skills you can edit.
- **list_own_files** — See all code files you can read and modify.

## Background Jobs (parallel execution)
- **job_spawn** happens automatically for slow tools (nmap, gobuster, sqlmap, hydra, ffuf, nikto).
  When you run these via execute_terminal, they return a job_id immediately. You keep working!
- **job_status** — Check status of a background job.
- **job_wait** — Wait for a job to complete (with timeout).
- **job_output** — Get full output from a completed job.
- **job_list** — List all running background jobs.
- **job_cancel** — Cancel a running job.
"""

    # Knowledge extras + evidence (B12-B15, B18)
    catalog += """## Knowledge & Evidence Tools
- **cve_advise_tools** — map a CVE/keyword to the tools that verify or exploit it.
- **kb_freshness** — KB age check; prompts a re-pull when stale.
- **evidence_capture** — seal a finding's evidence into the tamper-evident hash chain.
- **evidence_verify** — verify the evidence chain (tampering detection).
- **finding_dedup** — collapse same-root-cause findings into one with occurrences.
- **attack_paths** — probability-weighted attack-path scoring from findings.
"""

    # Fireteam (v5.1)
    catalog += """## Fireteam
- **fireteam_status** — check background specialist teams (deployed via action=deploy_subagent; results arrive automatically).
"""

    # Recipes section (A3)
    try:
        from suijin.modules.tools.lib.recipes import BUILT_IN_RECIPES

        if BUILT_IN_RECIPES:
            catalog += "## Tool Recipes (multi-tool macros)\n"
            for _rn, _steps in sorted(BUILT_IN_RECIPES.items()):
                catalog += (
                    f"- **recipe_run** ({_rn}: " + " -> ".join(st["tool"] for st in _steps) + ")\n"
                    f'  {{"tool": "recipe_run", "args": {{"name": "{_rn}", "target": "TARGET"}}}}\n'
                )
            catalog += "- **recipe_list** — every available recipe (built-in + user-defined).\n"
            catalog += "- **recipe_define** — persist your own macro as a JSON step list.\n"
    except Exception:  # noqa: BLE001
        pass

    # Addon tools section (zero-boilerplate drops)
    try:
        from suijin.modules.addons.entry import catalog_text

        _addon_cat = catalog_text()
        if _addon_cat:
            catalog += _addon_cat
    except Exception:  # noqa: BLE001
        pass

    # Analysis & utility routes that predate the curated prose above —
    # callable but previously invisible to the model (flexibility fix:
    # every routed tool must appear in the catalog exactly once).
    catalog += """## Analysis & Utility Tools (args in the registry below)
- **target_dossier** — per-target intelligence dossier (knowledge graph + failure history + notes).
- **payload_generate** — ready-made payloads by vulnerability type and framework.
- **mutate_wordlist** — expand a seed wordlist (leet, years, suffixes) into payloads/wordlists/.
- **cewl_words** — harvest a custom wordlist from a target URL's content.
- **diff_response** — diff baseline vs injected responses to expose subtle behavior changes.
- **rate_limit_check / rate_limit_all** — detect rate-limited endpoints before brute force.
- **attack_tree** — render a trace as an attack tree diagram for the report.
- **normalize_output** — normalize raw tool output for comparison/storage.
- **kb_read** — read one KB document by path (from search_kb results).
"""

    # ── THE KERNEL-RENDERED CAPABILITY SURFACE ──────────────────────
    # Every registered tool, rendered by the kernel from the LIVE
    # registry (Context.tool_reference) — what is registered is what
    # the agent sees; drift is impossible by construction. Falls back
    # to a manifest-derived rendering before any boot.
    try:
        from suijin.kernel.controller import last_context

        _ctx = last_context()
        reference = _ctx.tool_reference(core_first=("tools", "platform", "knowledge", "providers")) if _ctx else None
    except Exception:  # noqa: BLE001
        reference = None
    if reference is None:
        reference = _manifest_reference()
    catalog += "## ALL AVAILABLE TOOLS (complete — one line each)\n"
    catalog += "Every tool below is registered and callable RIGHT NOW. Args in parentheses.\n\n"
    catalog += reference + "\n\n"

    # ── skill docs: index only; detail via skill_read ────────────────
    try:
        from suijin.modules.skills.entry import skill_index

        _idx = skill_index()
        if _idx:
            catalog += "## PACK GUIDES\n" + _idx + "\nUse skill_read(pack) for full usage docs.\n\n"
    except Exception:  # noqa: BLE001
        pass

    # ── not-installed: one line, no wall ─────────────────────────────
    try:
        from suijin.modules.tools.lib.availability import missing_binaries

        _un = missing_binaries()
        if _un:
            catalog += f"## AVAILABILITY\n{len(_un)} tool(s) need binaries not installed on this host — calling them returns install hints; `suijin doctor` lists them.\n"
    except Exception:  # noqa: BLE001
        pass

    # KB feature gate: search_kb/kb_* degrade gracefully when not built
    if _kb is None:
        catalog += (
            "KB DISABLED — not built: search_kb, kb_stats, find_wordlist, suggest_exploit, "
            "extract_payloads return a 'not built' notice. Tell the operator to run `suijin pull kb`. "
            "Use web_search until then.\n\n"
        )

    catalog += """
## Attack Strategy (MUST FOLLOW)
1. **Recon and attack in parallel** — scanners (gobuster/nmap/nikto) run as BACKGROUND JOBS while you manually test every form, parameter, and endpoint already in front of you. Waiting for scans to finish before touching anything wastes the engagement.
2. **Knowledge base before attacking** — `search_kb` BEFORE every new attack technique, payload class, privesc path, or wordlist choice. If it says the KB is not built, tell the operator to run `suijin pull kb`.
3. **CVE before exploit** — `search_cve` after fingerprinting a service. Don't guess.
4. **Knowledge graph before payload** — `check_knowledge` before every new payload.
5. **Verify before claiming** — Confirm exploits with tool-call evidence. No hallucinations.
6. **Log everything** — `write_note` after every significant finding.
7. **Tool not found?** — ONE guess maximum, then ASK THE OPERATOR (action: ask_operator) where it is or whether it exists. Never guess repeatedly.
"""
    # LAZY REGISTRY LINE (2026-10-20): the agent sees the index size and
    # knows tool_search exists for everything else (CyberStrike budget-
    # visibility adaptation)
    with contextlib.suppress(Exception):
        _bl = catalog_budget_line()
        if _bl:
            catalog += "\n" + _bl + "\n"
    return catalog


def _manifest_reference() -> str:
    """Pre-boot fallback rendering (same shape as the kernel's
    tool_reference so the agent ALWAYS sees tools, even before any
    boot): pack manifests + every dispatch route not pack-owned."""
    from suijin.modules.loader import discover_modules, get_loaded_modules, get_module_tools

    discover_modules()
    mods = get_loaded_modules() or {}
    lines = []
    covered = set()
    for key in sorted(mods):
        tools = mods[key].get("manifest", {}).get("tools") or {}
        if not tools:
            continue
        lines.append(f"[{key}]")
        for name, t in sorted(tools.items()):
            covered.add(name)
            params = list((t.get("parameters") or {}) if isinstance(t, dict) else {})
            sig = f"{name}({', '.join(params)})" if params else f"{name}()"
            one = " ".join(str(t.get("description", "") if isinstance(t, dict) else "").split())[:90]
            lines.append(f"- {sig} — {one}")
    # core dispatch routes the packs don't own (deploy_subagent etc.) —
    # the contract is zero invisible tools in EVERY rendering mode
    leftover = sorted(set(list_route_tools()) - covered - set(get_module_tools()))
    if leftover:
        lines.append("[core]")
        lines += [f"- {n}()" for n in leftover]
    return "\n".join(lines)
