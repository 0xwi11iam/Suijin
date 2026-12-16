"""The mesh chats API (MESH-CHATS-FULL-PLAN §4) — rail, threads, operator inject.

The ROUTES are declared in ``ops_api.py`` on the ops router
(``APIRouter(prefix="/api/ops")``) so the prefix and auth stay ONE path; this
module holds the handlers they call. Thread id = ``<kind>:<slug>``
(``swarm:swarm-20261215-101500``, ``target:example-test``). Every read is the
channel store's own timeline (:mod:`suijin.server.swarm.mesh_channels`); the
operator's inject is written to the operator's own folder first and audited
as the operator.
"""

from __future__ import annotations

import time

from suijin.server.swarm import mesh_attachments, mesh_channels, mesh_mentions, mesh_roles, registry

#: short prefix the console's mesh page polls for the rail
RAIL_REFRESH_MS = 5000


def _now_iso(ts_ms: int | None = None) -> str:
    moment = (ts_ms or int(time.time() * 1000)) / 1000
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def parse_thread_id(thread_id: str) -> tuple[str, str] | None:
    """``<kind>:<slug>`` → (kind, slug); None when malformed or unknown kind."""
    kind, _, slug = str(thread_id or "").partition(":")
    if kind not in mesh_channels.CHANNEL_KINDS or not slug:
        return None
    return kind, slug


def thread_known(kind: str, slug: str) -> bool:
    """A thread exists when its channel has storage, or (a swarm) when the
    registry knows it: an empty swarm thread is a real, empty conversation,
    while ``swarm:nowhere`` is not a thread at all (404)."""
    try:
        if mesh_channels.channel_dir(kind, slug).is_dir():
            return True
    except ValueError:
        return False
    return kind == "swarm" and registry.load(slug) is not None


def _swarm_members(swarm_id: str) -> list[str]:
    """The swarm's member identities from its folder (the registry's truth):
    every agents/<identity> folder. The operator is not a member here (it is
    not a folder) — its row is the injects, and it is exempt from every gate."""
    folder = registry.find_folder(swarm_id)
    members: list[str] = []
    if folder is not None:
        agents_dir = folder / "agents"
        if agents_dir.is_dir():
            members = sorted(p.name for p in agents_dir.iterdir() if p.is_dir())
    return members


def _thread_summary(kind: str, slug: str, title: str) -> dict:
    entries = mesh_channels.channel_entries(kind, slug)
    last = entries[-1] if entries else {}
    return {
        "id": f"{kind}:{slug}",
        "title": title,
        "kind": kind,
        "last_ts": _now_iso(int(last.get("ts_ms") or 0)) if last else "",
        "unread": 0,  # per-thread dot default (plan §8.2): the operator surface has no read cursor yet
        "participants": mesh_channels.participants(entries),
    }


def _swarm_threads(swarm_id: str, title: str) -> list[dict]:
    """The swarm chat first (the row a swarm folder opens), then one DM row per
    member that has spoken: a row with no thread behind it does not render."""
    main = _thread_summary("swarm", swarm_id, title)
    entries = mesh_channels.channel_entries("swarm", swarm_id)
    speakers = {str(e.get("from") or "") for e in entries}
    rows = [main] if entries else []
    for member in _swarm_members(swarm_id):
        if member in speakers and member != "operator":
            rows.append(_thread_summary("swarm", swarm_id, member))
    return rows


def mesh_rail() -> dict:
    """Both rail sections: Engagements (targets with a mesh chat) and Swarms."""
    engagements: dict[str, dict] = {}
    swarms: list[dict] = []
    for definition in registry.list_swarms():
        target = str(definition.get("target") or "general")
        swarm_id = str(definition.get("id") or "")
        title = str(definition.get("title") or swarm_id)
        threads = _swarm_threads(swarm_id, title)
        if threads:
            swarms.append({"target": target, "swarm_id": swarm_id, "title": title, "threads": threads})
    root = mesh_channels.channels_root() / "target"
    if root.is_dir():
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            summary = _thread_summary("target", folder.name, folder.name)
            engagements.setdefault(folder.name, {"target": folder.name, "slug": folder.name, "threads": []})
            engagements[folder.name]["threads"].append(summary)
    return {"engagements": list(engagements.values()), "swarms": swarms}


def with_attachments(entry: dict) -> dict:
    """One message with its parsed attachment blocks beside the unchanged body.

    ``attachments: [{name, kind}]`` (text|image) appears only when the body
    carries blocks; the body itself is always the stored text, whole.
    """
    attached = mesh_attachments.parse(str(entry.get("body") or ""))
    return {**entry, "attachments": attached} if attached else dict(entry)


def mesh_thread(thread_id: str, limit: int = mesh_channels.DEFAULT_PAGE, before: str = "") -> dict:
    """One thread page (oldest first, ``has_more`` honest) plus participants."""
    parsed = parse_thread_id(thread_id)
    if parsed is None:
        return {"error": f"unknown thread {thread_id!r} (expected <kind>:<slug>)"}
    kind, slug = parsed
    if not thread_known(kind, slug):
        return {"error": f"unknown thread {thread_id!r}"}
    entries = mesh_channels.channel_entries(kind, slug)
    page = mesh_channels.page(entries, limit=limit, before=before or None)
    return {
        **page,
        "messages": [with_attachments(entry) for entry in page["messages"]],
        "participants": mesh_channels.participants(entries),
    }


def mesh_inject(thread_id: str, body: str, *, publish=None) -> dict:
    """The operator speaks into a thread (actor operator, audited).

    The write is the truth: stored in the operator's own out folder FIRST,
    then published (``publish`` is ops_api's bus helper, injected so this
    module never imports the web layer back).
    """
    parsed = parse_thread_id(thread_id)
    if parsed is None:
        return {"error": f"unknown thread {thread_id!r} (expected <kind>:<slug>)"}
    kind, slug = parsed
    if not thread_known(kind, slug):
        return {"error": f"unknown thread {thread_id!r}"}
    text = str(body or "").strip()
    if not text:
        return {"error": "a message body is required"}
    members = _swarm_members(slug) if kind == "swarm" else []
    mentions = mesh_mentions.expand_mentions(text, members)
    try:
        envelope = mesh_channels.publish(
            kind=kind,
            slug=slug,
            sender=mesh_roles.ROLE_OPERATOR,
            role=mesh_roles.ROLE_OPERATOR,
            body=text,
            mentions=mentions,
        )
    except ValueError as exc:
        return {"error": str(exc)}
    _audit_operator_inject(kind, slug, envelope)
    _wake_mentioned(kind, slug, envelope, members)
    _notify_recipients(kind, slug, envelope, members)
    published = bool(publish(_live_topic(kind, slug), {"kind": "mesh.message", "envelope": envelope})) if publish else False
    return {"ok": True, "envelope": envelope, "published": published}


def _notify_recipients(kind: str, slug: str, envelope: dict, members: list[str]) -> None:
    """The general backend notification (UPLOADS-BOXES-PLAN phase 3): a mesh
    message or DM queues ONE note for each recipient's next turn. A DM notifies
    only its ``to``; a channel message notifies every member except the sender.
    The note names the message id and any uploaded file ids its body carries."""
    try:
        from suijin.server.platform.lib import uploads
        from suijin.server.swarm import mesh_envelope, mesh_files

        to = str(envelope.get("to") or "")
        sender = str(envelope.get("from") or "")
        # a DM's recipient may be an agent outside ``members`` (a leader writing to
        # one agent, agents on another swarm's roster); a channel message goes to
        # every member but its sender.
        is_dm = bool(to) and to != mesh_envelope.TO_CHANNEL
        recipients = [to] if is_dm else [m for m in members if m != sender]
        ids = mesh_files.file_ids(str(envelope.get("body") or ""))
        files = f" (file ids: {', '.join(ids)})" if ids else ""
        for member in recipients:
            uploads.queue_general(
                member,
                f"mesh: a message arrived in {kind}:{slug} from {sender}"
                f" (msg {envelope.get('msg_id')}){files} — read it with read_mesh.",
            )
    except Exception:  # noqa: BLE001 — a notification must never fail the message
        pass



def _live_topic(kind: str, slug: str) -> str:
    """Where the live event goes so agents actually hear it: a swarm's
    agents subscribe to ``/mesh/<swarm>/<identity>`` and the broadcast
    ``/mesh/<swarm>/swarm`` (agent.py start), so a channel-wide message
    rides the broadcast topic; the target channel has its own topic."""
    return f"/mesh/{slug}/swarm" if kind == "swarm" else f"/mesh/target/{slug}"


def _audit_operator_inject(kind: str, slug: str, envelope: dict) -> None:
    from suijin.server.swarm import audit

    folder = registry.find_folder(slug) if kind == "swarm" else None
    if folder is not None:
        audit.append(folder, "mesh.operator.inject", mesh_roles.ROLE_OPERATOR,
                     {"thread": f"{kind}:{slug}", "msg_id": envelope.get("msg_id")})


def _wake_mentioned(kind: str, slug: str, envelope: dict, members: list[str]) -> None:
    """Every mentioned member that is a real member gets ONE wake notice in
    its own folder. A mention never decides who may READ."""
    if kind != "swarm":
        return
    for agent in envelope.get("mentions") or []:
        if agent in members:
            mesh_mentions.queue_wake(
                mesh_channels.node_dir(kind, slug, agent),
                msg_id=str(envelope.get("msg_id") or ""),
                agent=agent,
                channel=str(envelope.get("channel") or ""),
                sender=str(envelope.get("from") or ""),
            )
