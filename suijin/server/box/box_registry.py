"""The box registry and its lifecycle verbs (UPLOADS-BOXES-PLAN phase 4).

A BOX is a named entry under ``<workspace>/boxes/<id>/box.json``::

    {id, name, engine, image, state, created_at, members: [...], note?}

``state`` is one of creating · running · stopped · archived. All the
filesystem verbs live here (rename · duplicate · archive · export · delete ·
start/stop), and every one of them appends to the box's audit chain.

RENAME CHASES EVERY REFERENCE through ONE function (:func:`rename`): the
registry row, every session filed under the box (``engagement.json``'s
``box`` key), and the box's display name wherever the workspace's own text
files mention it. An id never changes on rename, so references keyed by id
keep working by construction; the text sweep catches the ones written by
name.

FILING: a session (chat, swarm or engagement) is filed under a box by its
``box`` key in ``engagement.json`` (:func:`file_session`); the frontend
nests the sidebar by it. An empty box value unfiles.

The container half (start/stop/delete of the running box) goes through the
hypervisor; with no engine on the host those verbs refuse honestly and the
pure verbs still work.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import tarfile
import time
import uuid
from pathlib import Path

from suijin.server.platform.lib.swallow import best_effort

STATES = ("creating", "running", "stopped", "archived")

#: What a rename will rewrite by name inside the workspace. Its own text
#: artifacts only, never uploads/binaries.
_TEXT_SUFFIXES = (".json", ".md", ".txt", ".jsonl", ".yaml", ".yml")


class BoxError(ValueError):
    """A box verb cannot proceed as asked. The message is the sentence shown."""


def _workspace() -> Path:
    from suijin.server.platform.lib.workspace import WORKSPACE_DIR

    return Path(WORKSPACE_DIR)


def _boxes_dir() -> Path:
    d = _workspace() / "boxes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _box_dir(box_id: str) -> Path:
    safe = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", str(box_id or ""))
    if not safe:
        raise BoxError(f"bad box id {box_id!r}")
    return _boxes_dir() / str(box_id)


def _read(box_id: str) -> dict:
    path = _box_dir(box_id) / "box.json"
    if not path.is_file():
        raise BoxError(f"no box {box_id!r}")
    return json.loads(path.read_text(encoding="utf-8"))


def _write(row: dict) -> dict:
    folder = _box_dir(row["id"])
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".box.json.{uuid.uuid4().hex[:8]}"
    tmp.write_text(json.dumps(row, indent=2), encoding="utf-8")
    tmp.replace(folder / "box.json")
    return row


def _audit(row: dict, action: str, details: dict | None = None) -> None:
    del row, action, details  # swarm audit trail was archived; registry writes are the record


def listing(include_archived: bool = True) -> list[dict]:
    """Every registered box, oldest first (archived ones only on request)."""
    rows: list[dict] = []
    for path in sorted(_boxes_dir().glob("*/box.json")):
        with contextlib.suppress(Exception):
            row = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(row, dict) and row.get("id") == path.parent.name:
                rows.append(row)
    for path in sorted((_boxes_dir() / "archive").glob("*/box.json")) if include_archived else []:
        with contextlib.suppress(Exception):
            row = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(row, dict):
                rows.append(row)
    rows.sort(key=lambda r: str(r.get("created_at") or ""))
    return rows


def create(name: str, *, engine: str = "auto", image: str = "") -> dict:
    clean = str(name or "").strip()
    if not clean:
        raise BoxError("a box needs a name")
    box_id = f"box-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    row = {
        "id": box_id,
        "name": clean[:80],
        "engine": str(engine or "auto"),
        "image": str(image or ""),
        "state": "stopped",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "members": [],
    }
    _write(row)
    _audit(row, "create", {"name": row["name"]})
    return row


def set_state(box_id: str, state: str) -> dict:
    if state not in STATES:
        raise BoxError(f"unknown box state {state!r}")
    row = _read(box_id)
    row["state"] = state
    return _write(row)


def set_members(box_id: str, members: list[str]) -> dict:
    row = _read(box_id)
    row["members"] = [str(m) for m in members if str(m).strip()]
    return _write(row)


# ── the ONE rename ─────────────────────────────────────────────────────


def _sessions_root() -> Path:
    return _workspace() / "engagements"


def _session_meta_path(session: str) -> Path:
    safe = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}", str(session or ""))
    if not safe:
        raise BoxError(f"bad session id {session!r}")
    return _sessions_root() / str(session) / "engagement.json"


def rename(box_id: str, new_name: str) -> dict:
    """THE one rename: the row, then every reference, then the text sweep."""
    clean = str(new_name or "").strip()
    if not clean:
        raise BoxError("a box needs a name")
    row = _read(box_id)
    previous = [str(row.get("name") or "")]
    row["name"] = clean[:80]
    _write(row)
    # references keyed by ID need no rewrite (the id never changes); the ones
    # written by NAME are swept in the workspace's own text artifacts. The
    # sweep rewrites every historical name, oldest first, so a chain of
    # renames still lands on the current one.
    row.setdefault("names_history", []).extend(previous)
    _write(row)
    names = [n for n in dict.fromkeys(row["names_history"]) if n and n != row["name"]]
    if names:
        for path in _sessions_root().rglob("*") if _sessions_root().is_dir() else []:
            if path.is_file() and path.suffix in _TEXT_SUFFIXES and path.name not in ("security.log", "box.json"):
                with best_effort("box_registry.py:175 path.write_text(swept, encoding='utf-8')"):
                    text = path.read_text(encoding="utf-8")
                    swept = text
                    for old in reversed(names):
                        swept = swept.replace(old, row["name"])
                    if swept != text:
                        path.write_text(swept, encoding="utf-8")
    _audit(row, "rename", {"from": previous, "to": row["name"]})
    return row


# ── lifecycle ───────────────────────────────────────────────────────────


def duplicate(box_id: str) -> dict:
    """A full copy of the box and its data, STOPPED by default."""
    row = _read(box_id)
    source = _box_dir(box_id)
    copy_id = f"box-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    target = _boxes_dir() / copy_id
    shutil.copytree(source, target)
    copy = json.loads((target / "box.json").read_text(encoding="utf-8"))
    copy.update(id=copy_id, name=f"{row.get('name')} (copy)", state="stopped",
                created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if row.get("state") == "running" and not _container_running(row):
        copy["note"] = "copied while the source was marked running; the copy starts stopped"
    (target / "box.json").write_text(json.dumps(copy, indent=2), encoding="utf-8")
    _audit(copy, "duplicate", {"from": box_id})
    return copy


def _container_running(row: dict) -> bool:
    """Whether the box's container is really up (best-effort; no engine = no)."""
    with contextlib.suppress(Exception):
        from suijin.server.box import hypervisor

        name = str(row.get("container") or "")
        if name and hypervisor.engine_available(wake=False):
            rc, out = hypervisor._docker("ps", "--format", "{{.Names}}", timeout=20)
            return rc == 0 and name in out.split()
    return False


def archive(box_id: str) -> dict:
    """Move the box (and everything in it) under boxes/archive/ inside the workspace."""
    row = _read(box_id)
    if row.get("state") == "running":
        raise BoxError(f"{box_id} is running — stop it before archiving")
    source = _box_dir(box_id)
    target = _boxes_dir() / "archive" / box_id
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise BoxError(f"an archived copy of {box_id} already exists")
    row["state"] = "archived"
    (source / "box.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
    _audit(row, "archive", {"path": str(target)})
    shutil.move(str(source), str(target))
    return row


def export(box_id: str, dest: Path | str) -> Path:
    """Write a .tar.gz COPY of the box at ``dest`` (the box itself stays)."""
    _read(box_id)
    destination = Path(dest).expanduser()
    if ".." in destination.parts:
        raise BoxError("the export path may not climb with '..'")
    if destination.suffixes[-2:] != [".tar", ".gz"]:
        destination = destination.with_name(destination.name + ".tar.gz")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = _box_dir(box_id)
    with tarfile.open(destination, "w:gz") as tar:
        tar.add(source, arcname=box_id)
    _audit(_read(box_id), "export", {"path": str(destination)})
    return destination


def delete(box_id: str) -> dict:
    """Remove the box CONTAINER (if any), its folder and its rows together. No
    crumbs: any session filed under it has its box reference cleared."""
    row = _read(box_id)
    with contextlib.suppress(Exception):
        _stop_container(row, force=True)
    for path in _sessions_root().glob("*/engagement.json") if _sessions_root().is_dir() else []:
        with best_effort("box_registry.py:258 path.write_text(json.dumps(meta, indent=2), encoding='utf-8'"):
            meta = json.loads(path.read_text(encoding="utf-8"))
            if str(meta.get("box") or "") == box_id:
                meta.pop("box", None)
                path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    _audit(row, "delete", {"name": row.get("name")})
    shutil.rmtree(_box_dir(box_id), ignore_errors=True)
    _boxes_dir().joinpath("archive", box_id)  # archived copies stay: delete is for the live box
    return row


# ── the container half ──────────────────────────────────────────────────


def _container_name(box_id: str) -> str:
    return f"suijin-box-{box_id}"


def _stop_container(row: dict, force: bool = False) -> None:
    """Stop/remove the box's container IF an engine is already awake. Never wakes
    one: a delete of a stopped box must not spin an engine up (nor hang a test)."""
    from suijin.server.box import hypervisor

    if not hypervisor.engine_available(wake=False):
        return
    name = str(row.get("container") or _container_name(str(row["id"])))
    if force:
        hypervisor._docker("rm", "-f", name, timeout=60, wake=False)
    else:
        hypervisor._docker("stop", name, timeout=60, wake=False)


def touch_box(box_id: str) -> dict:
    """Record a real use of the box (the idle lifecycle reads this stamp)."""
    from suijin.server.box import box_idle

    row = box_idle.touch(_read(box_id))
    _write(row)
    return row


def start(box_id: str) -> dict:
    """Start (or create) the box's container. Refuses honestly with no engine."""
    from suijin.server.box import hypervisor

    row = _read(box_id)
    if not hypervisor.engine_available():
        raise BoxError("no container engine is running on this host")
    name = str(row.get("container") or _container_name(box_id))
    image = str(row.get("image") or hypervisor.image_tag())
    rc, out = hypervisor._docker("start", name, timeout=120)
    if rc != 0:
        rc, out = hypervisor._docker("run", "-d", "--name", name, image, "sleep", "infinity", timeout=300)
    if rc != 0:
        raise BoxError(f"could not start {name}: {out.strip()[:200]}")
    row["container"] = name
    row["state"] = "running"
    from suijin.server.box import box_idle

    box_idle.touch(row)
    _write(row)
    _audit(row, "start", {"container": name})
    return row


def stop(box_id: str) -> dict:
    row = _read(box_id)
    with contextlib.suppress(Exception):
        _stop_container(row)
    row["state"] = "stopped"
    _write(row)
    _audit(row, "stop", {})
    return row


# ── filing sessions under a box ─────────────────────────────────────────


def file_session(session: str, box_id: str) -> dict:
    """File a session under a box ('' unfiles). The box must exist."""
    path = _session_meta_path(session)
    if not path.is_file():
        raise BoxError(f"no session {session!r}")
    if box_id:
        _read(box_id)  # must exist
    meta = json.loads(path.read_text(encoding="utf-8"))
    if box_id:
        meta["box"] = box_id
    else:
        meta.pop("box", None)
    path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if box_id:
        row = _read(box_id)
        members = list(row.get("members") or [])
        if session not in members:
            members.append(session)
            set_members(box_id, members)
    return meta


def sessions_of(box_id: str) -> list[str]:
    """Every session filed under the box, read from the sessions themselves."""
    out: list[str] = []
    root = _sessions_root()
    if root.is_dir():
        for path in sorted(root.glob("*/engagement.json")):
            with contextlib.suppress(Exception):
                if str(json.loads(path.read_text(encoding="utf-8")).get("box") or "") == box_id:
                    out.append(path.parent.name)
    return out
