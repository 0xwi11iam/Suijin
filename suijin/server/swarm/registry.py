"""The swarm registry — a swarm is a thing with a definition (operator plan, 2026-11-28).

Today a "swarm" is only a name string shared by rows in swarm.db. This module makes it a
THING: one folder per swarm with ``swarm.json`` as the definition of record — the mission,
the lanes, the agents asked for (host/boxed), the brain, the engine, the status — plus the
journal, the inbox, the exploits and findings, and the agents' workspace in one place::

    ~/.suijin/Targets/<target>/swarms/<swarm-id>/
        swarm.json      the definition (written atomically; the folder is its truth)
        events.jsonl    the journal
        inbox/ exploits/ findings/ home/

Legacy engagements (``~/.suijin/engagements/<slug>``) stay readable — ``list_swarms`` folds
them in as ``legacy`` status so the archive never loses a row; physical migration is its own
tested step (``migrate_legacy``), not a side effect.

Every writer is atomic (tmp + rename) and every reader tolerates a torn file: the registry
is read by the web console, the TUI and the agents at the same time.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

SWARM_STATUSES = ("defining", "running", "paused", "stopped", "done", "expired")

# THE LEADER'S AUTHORITY (operator 2026-12-07): every axis a leader can be granted,
# default minimal. A knob only binds where a path EXISTS — `fleet` is honest in the
# UI about the leader having no spawn/kill path today; the mesh axes are enforced
# server-side (workers never leave their swarm; supervisor reads and external speech
# are checked + audited at the endpoint that carries them).
DEFAULT_LEADER_PERMISSIONS: dict = {
    "fleet": False,
    "mesh_supervisor": False,
    "mesh_external": False,
    "findings_direct": False,
    "tools": "recon",
    "max_turns": 200,
}

LEADER_TOOL_TIERS = ("recon", "exploitation", "maximum")


def leader_permissions(definition: dict | None) -> dict:
    """The swarm's leader permissions, defaults filled in — readers never guess."""
    perms = dict(DEFAULT_LEADER_PERMISSIONS)
    stored = (definition or {}).get("leader") or {}
    if isinstance(stored, dict):
        for key in DEFAULT_LEADER_PERMISSIONS:
            if key in stored:
                perms[key] = stored[key]
    if perms["tools"] not in LEADER_TOOL_TIERS:
        perms["tools"] = "recon"
    return perms



#: env override for tests (the tests never write into the real runtime root)
_ROOT_ENV = "SUIJIN_TARGETS_ROOT"


def targets_root() -> Path:
    """~/.suijin/Targets — one folder per target, swarms inside. The sandboxed agent
    (HOME inside the swarm folder) resolves through the pinned workspace, not its
    own HOME — otherwise an agent could never see its own swarm (seen live 2026-11-30)."""
    if os.environ.get(_ROOT_ENV):
        return Path(os.environ[_ROOT_ENV])
    with contextlib.suppress(Exception):
        # base_dir, NOT WORKSPACE_DIR: WORKSPACE_DIR is the config dir
        # (~/.suijin/config); the Targets root hangs off the runtime root.
        from suijin.server.platform.lib.workspace import base_dir

        return base_dir() / "Targets"
    return Path.home() / ".suijin" / "Targets"


def slugify(value: str) -> str:
    """The one slug rule (same as structured._slug, imported lazily when available)."""
    import re

    s = re.sub(r"[^a-z0-9]+", "-", str(value or "target").lower()).strip("-")
    return (s or "target")[:48]


def _scope_for(target: str) -> list[str]:
    """The hosts the operator named, as guardrail regexes: the bare domain, www,
    and every subdomain. This is what the operator AUTORISED by naming the target —
    no separate allowlist to forget (the live block, 2026-11-29)."""
    import re as _re
    # slugify lowercased and dashed; the real host needs the original dots back
    raw = _re.sub(r"[^a-z0-9.\-]+", "", str(target or "").lower().strip())
    if not raw:
        return []
    esc = _re.escape(raw)
    # A BARE WORD IS A BRAND, NOT A HOST (field 2026-12-08, operator: "immutable is
    # outside engagement scope"): "immutable" returned an EMPTY scope, and an empty
    # scope blocked everything — including immutable.com itself. A word the operator
    # types authorizes the word and every dot-form of it.
    tld = r"[a-z]{2,}"
    if "." not in raw:
        return [
            fr"^{esc}$",
            fr"^{esc}\.{tld}$",
            fr"^www\.{esc}\.{tld}$",
            fr"^.*\.{esc}\.{tld}$",
            fr"^.*\.{esc}$",
        ]
    return [fr"^{esc}$", fr"^www\.{esc}$", fr"^.*\.{esc}$"]


def new_swarm_id(moment: float | None = None) -> str:
    """swarm-2026-11-28-215300 — sortable, unique enough; a suffix breaks ties."""
    stamp = time.strftime("%Y-%m-%d-%H%M%S", time.gmtime(moment or time.time()))
    return f"swarm-{stamp}"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def create(
    target: str,
    title: str,
    *,
    lanes: list[str] | None = None,
    host_n: int = 0,
    boxed_n: int = 0,
    brain: dict | None = None,
    engine: str = "auto",
    permissions: str = "",
    mode: str = "",
    chat: str = "",
    swarm_id: str = "",
    headless: bool = False,
) -> dict:
    """Define a swarm: make the folder, write swarm.json, return the definition."""
    definition: dict[str, Any] = {
        "id": swarm_id or new_swarm_id(),
        "target": slugify(target),
        "title": str(title or "").strip(),
        "lanes": [str(lane).strip() for lane in (lanes or []) if str(lane).strip()],
        "agents": {"host": max(0, int(host_n or 0)), "boxed": max(0, int(boxed_n or 0))},
        "brain": dict(brain or {}),
        "engine": str(engine or "auto"),
        "permissions": str(permissions or ""),
        "mode": str(mode or ""),
        "scope": _scope_for(target),
        "chat": str(chat or ""),
        "headless": bool(headless),
        "status": "defining",
        "leader": {"permissions": dict(DEFAULT_LEADER_PERMISSIONS)},
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # SWARMS ARE FOLDERS NAMED BY THE OPERATOR (operator 2026-11-30: "when defined,
    # create a folder inside general instantly (named as the name the operator
    # provided in setup), and the folder should instantly be populated with like
    # agent-0003 or agent-0043"): the folder takes the slug of the operator's name;
    # the id stays a swarm-<ts> string INSIDE the file and every lookup resolves by
    # it (load/find_folder read the json, not the dirname).
    slug = slugify(definition["title"]) or definition["id"]
    directory = swarm_dir(definition["target"], slug)
    n = 2
    while directory.exists():
        directory = swarm_dir(definition["target"], f"{slug}-{n}")
        n += 1
    definition["folder"] = directory.name
    for sub in ("inbox", "exploits", "findings", "home"):
        (directory / sub).mkdir(parents=True, exist_ok=True)
    # THE POPULATION, AT DEFINE-SECOND: one folder per configured agent, named
    # agent-<NNN>-host|box, plus leader-agent. Pending until launch.
    agents_dir = directory / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    seq = 1
    for _ in range(definition["agents"]["host"]):
        d = agents_dir / f"agent-{seq:04d}-host"
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps({"identity": d.name, "kind": "swarm", "role": "worker", "state": "pending"}))
        seq += 1
    for _ in range(definition["agents"]["boxed"]):
        d = agents_dir / f"agent-{seq:04d}-box"
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps({"identity": d.name, "kind": "swarm", "role": "worker", "state": "pending"}))
        seq += 1
    leader = agents_dir / "leader-agent"
    leader.mkdir(parents=True, exist_ok=True)
    (leader / "status.json").write_text(json.dumps({"identity": "leader-agent", "kind": "swarm", "role": "leader", "state": "pending"}))
    _atomic_write(directory / "swarm.json", json.dumps(definition, indent=2, ensure_ascii=False) + "\n")
    return definition


def claim_agent_folder(swarm_id: str, role: str) -> str | None:
    """The first pending agent folder of this role — its NAME becomes the agent's
    identity at spawn (agent-0001-host). Returns None when the population is spent."""
    definition = load(swarm_id)
    if not definition:
        return None
    folder = find_folder(swarm_id)
    if not folder:
        return None
    agents_dir = folder / "agents"
    with contextlib.suppress(OSError):
        for path in sorted(agents_dir.glob(f"agent-*-{role}")):
            try:
                status = json.loads((path / "status.json").read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — torn file is still a claimable folder
                status = {}
            if status.get("state") == "pending":
                status["state"] = "spawning"
                (path / "status.json").write_text(json.dumps(status, indent=2))
                return path.name
    return None


def swarm_dir(target_slug: str, swarm_id: str) -> Path:
    return targets_root() / slugify(target_slug) / "swarms" / swarm_id


def load(swarm_id: str) -> dict | None:
    """The definition by id, searching every target. Torn files read as None."""
    with contextlib.suppress(OSError):
        for path in targets_root().glob("*/swarms/*/swarm.json"):
            with contextlib.suppress(Exception):
                data = json.loads(path.read_text(encoding="utf-8"))
                # the FOLDER NAME is the leader's business (it renames the swarm);
                # identity lives INSIDE the file
                if isinstance(data, dict) and (data.get("id") == swarm_id or path.parent.name == swarm_id):
                    return data if isinstance(data, dict) else None
    return None


def save(definition: dict) -> dict:
    """Persist a definition (status changes, agent registration). Returns it."""
    swarm_id = str(definition.get("id") or "")
    target = slugify(str(definition.get("target") or ""))
    if not swarm_id or not target:
        raise ValueError("definition needs id and target")
    definition["target"] = target
    # the folder carries the operator's name — resolve it by the id inside (2026-11-30)
    folder = find_folder(swarm_id) or swarm_dir(target, swarm_id)
    _atomic_write(
        folder / "swarm.json", json.dumps(definition, indent=2, ensure_ascii=False) + "\n"
    )
    return definition


def rename(swarm_id: str, title: str) -> dict | None:
    """The LEADER NAMES THE SWARM (operator 2026-11-30: "the first thing is the
    leader homes itself and renames the swarm folder"): the title and the folder
    name take the leader's name; the id never changes (rows, homes and the bus
    keep working). Torn reads leave the swarm untouched."""
    definition = load(swarm_id)
    if not definition:
        return None
    clean = slugify(str(title or "")).strip("-")[:48] or swarm_id
    old_dir = swarm_dir(str(definition.get("target") or "general"), swarm_id)
    new_dir = old_dir.parent / clean
    n = 2
    while new_dir.exists() and new_dir != old_dir:
        new_dir = old_dir.parent / f"{clean}-{n}"
        n += 1
    definition["title"] = str(title or definition.get("title") or swarm_id)
    definition["renamedByLeader"] = True
    if new_dir != old_dir and not new_dir.exists():
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            old_dir.rename(new_dir)
    save(definition)
    return load(swarm_id)


def set_status(swarm_id: str, status: str) -> dict | None:
    if status not in SWARM_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    data = load(swarm_id)
    if data is None:
        return None
    data["status"] = status
    data.setdefault("history", []).append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "status": status})
    return save(data)


def delete(swarm_id: str) -> bool:
    """The folder and everything in it. Stop first — this is the second half only."""
    data = load(swarm_id)
    if data is None:
        return False
    import shutil

    # the folder may carry the operator's name (find_folder resolves by the id inside)
    folder = find_folder(swarm_id) or swarm_dir(str(data["target"]), swarm_id)
    shutil.rmtree(folder, ignore_errors=True)
    # prune the empty parents left behind (seen live: Targets/local-check/swarms/ empty)
    parent = folder.parent
    while str(parent).startswith(str(targets_root())) and parent != targets_root():
        with contextlib.suppress(OSError):
            parent.rmdir()
        parent = parent.parent
    return True


def list_swarms(include_legacy: bool = True) -> list[dict]:
    """Every definition, newest first. Legacy engagement folders fold in (status
    ``legacy``) so the archive and the new layout read as one list."""
    out: list[dict] = []
    with contextlib.suppress(OSError):
        for path in targets_root().glob("*/swarms/*/swarm.json"):
            with contextlib.suppress(Exception):
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("id"):
                    data["folder"] = str(path.parent)
                    out.append(data)
    if include_legacy:
        engagements = Path.home() / ".suijin" / "engagements"
        with contextlib.suppress(OSError):
            for meta in engagements.glob("*/engagement.json"):
                with contextlib.suppress(Exception):
                    data = json.loads(meta.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        continue
                    # CHATS ARE NOT SWARMS (operator 2026-11-30): a chat folder (the
                    # leader's among them) never folds into the swarm list — it made a
                    # phantom folder named after the leader's id in the sidebar.
                    # A chat is never a swarm - by EITHER spelling on disk: the
                    # canonical `kind` or the older `request_kind` (a chat folder
                    # with request_kind=chat used to leak into the swarm list, and
                    # the page then polled metrics for a swarm that never existed).
                    if "chat" in (str(data.get("kind") or "").lower(), str(data.get("request_kind") or "").lower()):
                        continue
                    out.append(
                        {
                            "id": meta.parent.name,
                            "target": slugify(str(data.get("target") or data.get("target_label") or meta.parent.name)),
                            "title": str(data.get("title") or data.get("objective") or meta.parent.name),
                            "status": "legacy",
                            "created": str(data.get("created") or data.get("ts") or ""),
                            "folder": str(meta.parent),
                        }
                    )
    out.sort(key=lambda d: str(d.get("created") or ""), reverse=True)
    return out


def find_folder(swarm_id: str, legacy_root: Path | None = None) -> Path | None:
    """Where a swarm/engagement folder lives: the caller's legacy root first, then the
    Targets layout. ONE resolver for every consumer of an engagement folder — after the
    S0 migration nothing may hard-code ``~/.suijin/engagements`` alone."""
    # REGISTRY SWARMS FIRST (operator 2026-11-30, seen live): a swarm-<ts> id whose
    # journal ALSO leaked into engagements/ must resolve to ITS OWN folder — the
    # registry folder is the truth, the legacy engagement folder is the archive.
    with contextlib.suppress(OSError):
        for pattern in ("*/swarms/*/swarm.json", "*/swarms/*/engagement.json"):
            for path in targets_root().glob(pattern):
                if path.parent.name == swarm_id:
                    return path.parent
        # the leader RENAMES the folder: identity lives inside swarm.json
        for path in targets_root().glob("*/swarms/*/swarm.json"):
            with contextlib.suppress(Exception):
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("id") == swarm_id:
                    return path.parent
    if legacy_root is not None:
        legacy = legacy_root / swarm_id
        if legacy.is_dir():
            return legacy
    else:
        legacy = Path.home() / ".suijin" / "engagements" / swarm_id
        if legacy.is_dir():
            return legacy
    return None


def migrate_legacy(swarm_id: str, *, dry_run: bool = False) -> dict | None:
    """Move one legacy engagement folder into the Targets layout.

    ``~/.suijin/engagements/<id>`` → ``Targets/<target>/swarms/<id>``. The engagement.json
    metadata folds into swarm.json (status ``stopped`` — the run is not live anymore).
    Returns a report instead of raising; callers decide what to tell the operator.
    """
    engagements = Path.home() / ".suijin" / "engagements"
    source = engagements / swarm_id
    meta_path = source / "engagement.json"
    if not meta_path.exists():
        return {"moved": False, "reason": "no engagement.json — not a real engagement"}
    with contextlib.suppress(Exception):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta = meta if isinstance(meta, dict) else {}
    target = slugify(str(meta.get("target") or meta.get("target_label") or swarm_id))
    destination = swarm_dir(target, swarm_id)
    report: dict[str, Any] = {"moved": False, "target": target, "to": str(destination)}
    if destination.exists():
        report["reason"] = "destination already exists"
        return report
    if dry_run:
        report["dry_run"] = True
        report["moved"] = True
        return report
    destination.parent.mkdir(parents=True, exist_ok=True)
    import shutil

    shutil.move(str(source), str(destination))
    definition = {
        "id": swarm_id,
        "target": target,
        "title": str(meta.get("title") or meta.get("objective") or swarm_id),
        "lanes": [],
        "agents": {"host": 0, "boxed": 0},
        "brain": dict(meta.get("brain") or {}),
        "engine": str(meta.get("engine") or "auto"),
        "permissions": str(meta.get("permissions") or ""),
        "mode": str(meta.get("mode") or ""),
        "chat": str(meta.get("chat") or ""),
        "status": "stopped",
        "created": str(
            meta.get("created") or meta.get("createdAt") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ),
        "migrated_from": str(source),
    }
    _atomic_write(destination / "swarm.json", json.dumps(definition, indent=2, ensure_ascii=False) + "\n")
    report["moved"] = True
    return report

def swarm_target(swarm_id: str) -> str:
    """The TARGET a swarm hunts, from its definition — the slug id carries no dots, so
    the scope regexes must come from the target the operator named, not the id
    (a target stayed blocked while its id claimed a hunt, 2026-11-29)."""
    import json as _json
    # the new layout: Targets/<target>/swarms/<id>/swarm.json
    with contextlib.suppress(OSError, StopIteration):
        for folder in targets_root().glob("*/swarms/" + swarm_id):
            data = _json.loads((folder / "swarm.json").read_text())
            return str(data.get("target") or "")
    # the legacy layout: engagements/<id>/engagement.json (chat-started hunts live there)
    engagements = Path.home() / ".suijin" / "engagements"
    with contextlib.suppress(OSError, StopIteration):
        legacy = engagements / swarm_id / "engagement.json"
        return str(_json.loads(legacy.read_text()).get("target") or "")
    return ""
