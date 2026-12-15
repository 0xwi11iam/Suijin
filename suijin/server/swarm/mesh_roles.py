"""Who may speak where: mesh roles and the publish gate (MESH-CHATS-FULL-PLAN §2).

Roles come from the EXISTING registry, never from a caller's claim:

* ``leader``   the ``leader-agent`` identity of a swarm (its status.json
               says role leader; the folder is the truth, like the sidebar)
* ``agent``    any other member identity of a swarm (worker)
* ``operator`` the human, through the ops API (audited as operator there)

The gate is one function, :func:`publish_allowed`, and every denial is
:func:`deny`-audited into the swarm's hash-chained audit trail before it
returns. Rules:

* swarm channel  — leader, agents and operator may all speak
* target channel — leader-only, the operator exempt
* cross-target   — a swarm homed to another target can never speak here
* a worker never speaks outside its own swarm channel
"""

from __future__ import annotations

import contextlib
from pathlib import Path

ROLE_LEADER = "leader"
ROLE_AGENT = "agent"
ROLE_OPERATOR = "operator"
LEADER_IDENTITY = "leader-agent"


def resolve_role(swarm_folder: Path | None, identity: str) -> str:
    """The role of one identity inside a swarm folder, from its status.json.

    Missing folder or status file → ``agent`` (the least authority), never
    a leader by accident. The operator is not a swarm member; callers that
    act for the operator pass ``operator`` explicitly.
    """
    who = str(identity or "").strip()
    if who == ROLE_OPERATOR:
        return ROLE_OPERATOR
    if who == LEADER_IDENTITY:
        return ROLE_LEADER
    if swarm_folder is None or not who:
        return ROLE_AGENT
    with contextlib.suppress(OSError, ValueError):
        import json

        status = json.loads((swarm_folder / "agents" / who / "status.json").read_text(encoding="utf-8"))
        if isinstance(status, dict) and str(status.get("role") or "") == ROLE_LEADER:
            return ROLE_LEADER
    return ROLE_AGENT


def deny(swarm_folder: Path | None, actor: str, role: str, *, channel: str, reason: str, attempted: str = "") -> None:
    """Record a refused publish in the swarm's audit chain. The trail is the
    point: a denial nobody can see never happened."""
    if swarm_folder is None:
        return
    with contextlib.suppress(Exception):
        from suijin.server.swarm import audit

        audit.append(
            swarm_folder,
            "mesh.publish.denied",
            str(actor or "unknown"),
            {"channel": channel, "role": role, "reason": reason, **({"attempted": attempted} if attempted else {})},
        )


def publish_allowed(
    *,
    swarm_folder: Path | None,
    swarm_id: str,
    identity: str,
    role: str,
    kind: str,
    slug: str,
    swarm_target: str,
) -> tuple[bool, str]:
    """Can this identity publish into ``<kind>:<slug>``? Returns (ok, reason).

    ``swarm_id`` is the caller's own swarm (from swarm.json, never the folder
    name). A refusal's reason is the honest sentence the caller returns; the
    denial itself is audited here so no caller can forget to.
    """
    channel = f"{kind}:{slug}"
    if role == ROLE_OPERATOR:
        return True, ""
    if kind == "target":
        if slug != swarm_target:
            reason = f"cross-target talk is forbidden: this swarm hunts {swarm_target or 'nothing'}, not {slug}"
        elif role != ROLE_LEADER:
            reason = "the target channel is leader-only; workers speak in their swarm channel"
        else:
            return True, ""
        deny(swarm_folder, identity, role, channel=channel, reason=reason)
        return False, reason
    if kind == "swarm":
        # a member's own swarm only: the slug must name THIS swarm. The id is
        # read from swarm.json (the folder name is the leader's to rename), so
        # the caller passes the slug its registry resolved, never a folder name.
        if swarm_folder is None or swarm_id != slug:
            reason = f"a worker can never publish outside its own swarm ({slug})"
            deny(swarm_folder, identity, role, channel=channel, reason=reason)
            return False, reason
        return True, ""
    reason = f"unknown channel kind {kind!r}"
    deny(swarm_folder, identity, role, channel=channel, reason=reason)
    return False, reason
