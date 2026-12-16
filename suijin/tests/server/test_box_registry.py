"""The box registry and its lifecycle verbs (UPLOADS-BOXES-PLAN phase 4).

A box is a named entry under <workspace>/boxes/<id>/box.json: id, name, engine,
image, state, created-at and its members (swarms/engagements). The pure parts
are fully tested here — rename chases EVERY reference through one function,
duplicate copies the data (stopped), archive moves the folder inside the
workspace, export writes a valid .tar.gz, delete leaves no crumbs, and a
session can be FILED under a box. The container-bound parts run against the
real engine only when one is present, and are skipped honestly otherwise.
"""

from __future__ import annotations

import json
import tarfile

import pytest

from suijin.server.box import box_registry


@pytest.fixture()
def boxes(tmp_path, monkeypatch):
    """A temp workspace plus a temp session root the filing tests read."""
    ws = tmp_path / ".suijin"
    (ws / "engagements").mkdir(parents=True)
    monkeypatch.setattr(box_registry, "_workspace", lambda: ws)
    return ws


def _box(name="Box 1", **over):
    return box_registry.create(name=name, engine="orbstack", image="suijin/sandbox-base:test", **over)


# ── the registry ───────────────────────────────────────────────────────────────────────────


class TestRegistry:
    def test_a_box_lands_under_boxes_with_a_manifest(self, boxes):
        row = _box()
        path = boxes / "boxes" / row["id"] / "box.json"
        assert path.is_file()
        stored = json.loads(path.read_text())
        assert stored["name"] == "Box 1" and stored["state"] == "stopped"
        assert stored["engine"] == "orbstack" and stored["members"] == []
        assert stored["created_at"].endswith("Z")

    def test_a_second_box_of_the_same_name_gets_a_distinct_id(self, boxes):
        first, second = _box(), _box()
        assert first["id"] != second["id"]
        assert len(box_registry.listing()) == 2

    def test_a_manifest_with_a_traversing_id_is_never_read(self, boxes, tmp_path):
        evil = boxes / "boxes" / ".." / "escape"
        evil.mkdir(parents=True, exist_ok=True)
        (evil / "box.json").write_text(json.dumps({"id": "../escape", "name": "evil"}))
        assert all(row["name"] != "evil" for row in box_registry.listing())


# ── rename chases every reference ─────────────────────────────────────────────────────────


class TestRename:
    def test_rename_chases_the_registry_sessions_and_members(self, boxes):
        row = _box("Box 1")
        session_dir = boxes / "engagements" / "chat-1"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text(json.dumps({"name": "a chat", "box": row["id"]}))
        box_registry.file_session("chat-1", row["id"])
        box_registry.set_members(row["id"], ["swarm-a", "eng-1"])

        renamed = box_registry.rename(row["id"], "Renamed box")
        assert renamed["name"] == "Renamed box"
        # ONE registry entry, same id (the folder does not lie about identity)
        stored = json.loads((boxes / "boxes" / row["id"] / "box.json").read_text())
        assert stored["name"] == "Renamed box"
        # the session filed under it still points at the same id
        assert json.loads((session_dir / "engagement.json").read_text())["box"] == row["id"]
        # members kept
        assert stored["members"] == ["swarm-a", "eng-1"]
        # and every reference in the workspace that named the old display name is chased
        note = boxes / "engagements" / "chat-1" / "notes.md"
        note.write_text("filed under Box 1")
        box_registry.rename(row["id"], "Final box")
        assert "Final box" in note.read_text() and "Box 1" not in note.read_text()

    def test_rename_of_an_unknown_box_is_a_sentence(self, boxes):
        with pytest.raises(box_registry.BoxError) as refused:
            box_registry.rename("nope", "x")
        assert "nope" in str(refused.value)

    def test_rename_refuses_an_empty_name(self, boxes):
        row = _box()
        with pytest.raises(box_registry.BoxError):
            box_registry.rename(row["id"], "   ")


# ── duplicate / archive / export / delete ────────────────────────────────────────────────


class TestLifecycle:
    def test_duplicate_copies_the_data_and_starts_stopped(self, boxes):
        row = _box("Box 1")
        (boxes / "boxes" / row["id"] / "data").mkdir()
        (boxes / "boxes" / row["id"] / "data" / "x.txt").write_text("payload")
        copy = box_registry.duplicate(row["id"])
        assert copy["id"] != row["id"] and copy["name"] == "Box 1 (copy)"
        assert copy["state"] == "stopped"
        assert (boxes / "boxes" / copy["id"] / "data" / "x.txt").read_text() == "payload"
        assert copy["members"] == row["members"]

    def test_duplicate_reports_when_a_running_box_cannot_be_copied_live(self, boxes, monkeypatch):
        row = _box()
        box_registry.set_state(row["id"], "running")
        monkeypatch.setattr(box_registry, "_container_running", lambda box: False)
        copy = box_registry.duplicate(row["id"])
        assert copy["state"] == "stopped"
        assert "stopped" in copy.get("note", "")

    def test_archive_moves_the_folder_under_boxes_archive(self, boxes):
        row = _box()
        archived = box_registry.archive(row["id"])
        assert archived["state"] == "archived"
        assert (boxes / "boxes" / "archive" / row["id"] / "box.json").is_file()
        assert not (boxes / "boxes" / row["id"]).exists()  # moved, not copied
        # the box is archived, not gone: it leaves the LIVE listing only
        assert all(r["id"] != row["id"] for r in box_registry.listing(include_archived=False))
        assert [r["state"] for r in box_registry.listing() if r["id"] == row["id"]] == ["archived"]

    def test_export_writes_a_valid_tar_gz_at_the_chosen_path(self, boxes, tmp_path):
        row = _box()
        (boxes / "boxes" / row["id"] / "data").mkdir()
        (boxes / "boxes" / row["id"] / "data" / "x.txt").write_text("payload")
        dest = tmp_path / "out" / f"{row['id']}.tar.gz"
        written = box_registry.export(row["id"], dest)
        assert written == dest and dest.is_file()
        with tarfile.open(dest, "r:gz") as tar:
            names = tar.getnames()
            assert any(n.endswith("box.json") for n in names)
            assert any(n.endswith("data/x.txt") for n in names)
        # the box itself is untouched by an export
        assert (boxes / "boxes" / row["id"] / "box.json").is_file()

    def test_export_refuses_a_path_outside_tmp_style_dotdot(self, boxes, tmp_path):
        row = _box()
        with pytest.raises(box_registry.BoxError):
            box_registry.export(row["id"], tmp_path / ".." / "escape.tar.gz")

    def test_delete_removes_the_folder_and_leaves_no_crumbs(self, boxes):
        row = _box()
        session_dir = boxes / "engagements" / "chat-2"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text(json.dumps({"box": row["id"]}))
        box_registry.delete(row["id"])
        assert not (boxes / "boxes" / row["id"]).exists()
        assert box_registry.listing() == []
        # the filed session's box reference is cleared, not left dangling
        assert "box" not in json.loads((session_dir / "engagement.json").read_text())


# ── filing sessions under a box ──────────────────────────────────────────


class TestFiling:
    def test_a_session_files_under_a_box_and_shows_in_the_listing(self, boxes):
        row = _box()
        session_dir = boxes / "engagements" / "swarm-1"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text(json.dumps({"name": "a swarm"}))
        box_registry.file_session("swarm-1", row["id"])
        assert json.loads((session_dir / "engagement.json").read_text())["box"] == row["id"]
        assert box_registry.sessions_of(row["id"]) == ["swarm-1"]

    def test_filing_under_an_unknown_box_is_refused(self, boxes):
        session_dir = boxes / "engagements" / "s"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text("{}")
        with pytest.raises(box_registry.BoxError):
            box_registry.file_session("s", "no-such-box")

    def test_unfiling_clears_the_box(self, boxes):
        row = _box()
        session_dir = boxes / "engagements" / "s"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text("{}")
        box_registry.file_session("s", row["id"])
        box_registry.file_session("s", "")
        assert "box" not in json.loads((session_dir / "engagement.json").read_text())


# ── the container-bound verbs: real engine or an honest skip ─────────────────


@pytest.fixture()
def engine_or_skip():
    from suijin.server.box import hypervisor

    if not hypervisor.engine_available(wake=False):
        pytest.skip("no container engine on this host — the container half is skipped honestly")
    return hypervisor


class TestWithEngine:
    def test_a_box_can_be_created_started_and_deleted_with_its_container(self, engine_or_skip):
        row = _box("Engine box")
        try:
            assert box_registry.start(row["id"])["state"] == "running"
            assert box_registry.stop(row["id"])["state"] == "stopped"
        finally:
            box_registry.delete(row["id"])  # every container started is deleted
        assert not box_registry.listing()


# ── the HTTP surface: every verb has its route ─────────────────────────────


class TestRoutes:
    def test_every_verb_has_a_route(self):
        from suijin.server.web import ops_api

        def handler_for(path: str, method: str = "POST"):
            for route in ops_api.router.routes:
                if getattr(route, "path", "") == path and method in (getattr(route, "methods", set()) or set()):
                    return getattr(route, "endpoint", None).__name__
            return None

        assert handler_for("/api/ops/boxes/registry", "GET") == "ops_box_registry_list"
        assert handler_for("/api/ops/boxes/registry") == "ops_box_registry_create"
        for verb in ("start", "stop", "rename", "duplicate", "archive", "export", "delete", "file"):
            assert handler_for("/api/ops/boxes/registry/{box_id}/{verb}") == "ops_box_registry_verb", verb
        assert handler_for("/api/ops/boxes/sandboxes/{name}/start") == "ops_sandbox_start"

    def test_the_route_runs_the_verbs_and_refuses_bad_input(self, boxes, tmp_path):
        from suijin.server.web import ops_api

        row = ops_api.ops_box_registry_create({"name": "Route box"})["box"]
        assert [b["id"] for b in ops_api.ops_box_registry_list()["boxes"]] == [row["id"]]
        assert ops_api.ops_box_registry_verb(row["id"], "rename", {"name": "Renamed"})["box"]["name"] == "Renamed"
        dest = tmp_path / "exported.tar.gz"
        assert ops_api.ops_box_registry_verb(row["id"], "export", {"path": str(dest)})["ok"] and dest.is_file()
        copy = ops_api.ops_box_registry_verb(row["id"], "duplicate", {})["box"]
        assert copy["id"] != row["id"]
        assert ops_api.ops_box_registry_verb(copy["id"], "delete", {})["ok"]
        assert ops_api.ops_box_registry_verb(row["id"], "nosuchverb", {}).status_code == 404
        assert ops_api.ops_box_registry_verb("no-such-box", "rename", {"name": "x"}).status_code == 400

    def test_the_session_record_carries_its_box(self, boxes, monkeypatch):
        from suijin.server.web import console_api

        monkeypatch.setattr(console_api, "_ws", lambda: boxes)
        row = _box()
        session_dir = boxes / "engagements" / "swarm-9"
        session_dir.mkdir()
        (session_dir / "engagement.json").write_text(json.dumps({"name": "n", "box": row["id"]}))
        monkeypatch.setattr(console_api, "_live_agents", lambda *a, **k: [])
        monkeypatch.setattr(console_api, "_agent_views", lambda *a, **k: {})
        monkeypatch.setattr(console_api, "_chat_running", set())
        monkeypatch.setattr(console_api, "_real_target", lambda meta: "")
        assert console_api._desk_session("swarm-9")["box"] == row["id"]
