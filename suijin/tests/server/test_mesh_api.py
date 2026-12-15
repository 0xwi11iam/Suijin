"""The mesh chats API (MESH-CHATS-FULL-PLAN P4): rail shape in both sections,
thread paging with an honest has_more, operator inject audited, unknown
thread → 404, and the live mesh.message event.

Isolated runtime: $SUIJIN_MESH_ROOT under tmp, a registry Targets root under
tmp, and a recording bus publisher (no real coordinator).
"""

from __future__ import annotations

import json

import pytest

from suijin.server.swarm import audit, mesh_channels, mesh_mentions, registry
from suijin.server.web import mesh_api, ops_api


@pytest.fixture()
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv(mesh_channels.ROOT_ENV, str(tmp_path / "mesh"))
    monkeypatch.setenv(registry._ROOT_ENV, str(tmp_path / "Targets"))
    swarm = registry.create("example-test", "the mesh api swarm", host_n=2, boxed_n=0)
    folder = registry.find_folder(swarm["id"])
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(ops_api, "_publish", lambda topic, payload: sent.append((topic, payload)) or True)
    return {"swarm": swarm, "folder": folder, "sent": sent, "mesh": tmp_path / "mesh"}


def _publish(swarm_id: str, sender: str, body: str, **kw) -> dict:
    return mesh_channels.publish(kind="swarm", slug=swarm_id, sender=sender, role="agent", body=body, **kw)


# ── rail ───────────────────────────────────────────────────────────────


def test_the_rail_has_both_sections(runtime):
    swarm_id = runtime["swarm"]["id"]
    _publish(swarm_id, "agent-0001-host", "hello from the swarm")
    mesh_channels.publish(kind="target", slug="example-test", sender="leader-agent", role="leader",
                          body="leaders talking", ts_ms=5000)
    rail = ops_api.ops_mesh_rail()
    assert set(rail) == {"engagements", "swarms"}
    assert [s["swarm_id"] for s in rail["swarms"]] == [swarm_id]
    swarm_folder = rail["swarms"][0]
    assert swarm_folder["target"] == "example-test" and swarm_folder["title"] == "the mesh api swarm"
    thread = swarm_folder["threads"][0]
    assert thread["id"] == f"swarm:{swarm_id}" and thread["kind"] == "swarm"
    assert thread["last_ts"].endswith("Z")
    assert {p["id"] for p in thread["participants"]} == {"agent-0001-host"}
    engagement = rail["engagements"][0]
    assert engagement["slug"] == "example-test" and engagement["threads"][0]["id"] == "target:example-test"


def test_the_rail_has_no_dead_rows(runtime):
    # a swarm that never spoke has no thread → no row (§5 "no dead rows")
    rail = ops_api.ops_mesh_rail()
    assert rail["swarms"] == [] and rail["engagements"] == []


def test_a_swarm_folder_lists_its_dm_rows_for_speakers_only(runtime):
    swarm_id = runtime["swarm"]["id"]
    _publish(swarm_id, "agent-0001-host", "one")
    rows = ops_api.ops_mesh_rail()["swarms"][0]["threads"]
    titles = [r["title"] for r in rows]
    assert titles[0] == "the mesh api swarm"  # the channel row is first
    assert "agent-0001-host" in titles  # the DM view row
    assert "agent-0002-host" not in titles  # never spoke → no row


# ── threads + paging ─────────────────────────────────────────────────


def test_a_thread_pages_and_says_when_more_exists(runtime):
    swarm_id = runtime["swarm"]["id"]
    ids = [_publish(swarm_id, "agent-0001-host", f"m{i}", ts_ms=1000 + i)["msg_id"] for i in range(5)]
    thread_id = f"swarm:{swarm_id}"
    first = mesh_api.mesh_thread(thread_id, limit=2)
    assert [m["msg_id"] for m in first["messages"]] == ids[3:] and first["has_more"] is True
    older = mesh_api.mesh_thread(thread_id, limit=2, before=ids[3])
    assert [m["msg_id"] for m in older["messages"]] == ids[1:3] and older["has_more"] is True
    oldest = mesh_api.mesh_thread(thread_id, limit=2, before=ids[1])
    assert [m["msg_id"] for m in oldest["messages"]] == ids[:1] and oldest["has_more"] is False
    assert {p["id"] for p in first["participants"]} == {"agent-0001-host"}


def test_the_thread_exposes_attachment_blocks_beside_the_whole_body(runtime):
    """Attachments ride the body inline; the thread API reads them back as
    {name, kind} while the body itself stays whole and unchanged."""
    swarm_id = runtime["swarm"]["id"]
    body = (
        "look at these\n\n"
        "[attachment: notes.md]\nthe text matters\n\n"
        "[attachment: p.png]\ndata:image/png;base64,iVBORw0KGgo="
    )
    _publish(swarm_id, "agent-0001-host", body)
    message = mesh_api.mesh_thread(f"swarm:{swarm_id}")["messages"][0]
    assert message["body"] == body
    assert message["attachments"] == [{"name": "notes.md", "kind": "text"}, {"name": "p.png", "kind": "image"}]


def test_a_plain_message_carries_no_attachments_key(runtime):
    swarm_id = runtime["swarm"]["id"]
    _publish(swarm_id, "agent-0001-host", "just words [in brackets]")
    assert "attachments" not in mesh_api.mesh_thread(f"swarm:{swarm_id}")["messages"][0]


def test_a_long_body_round_trips_whole_over_http(runtime):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ops_api.router)
    client = TestClient(app)
    swarm_id = runtime["swarm"]["id"]
    body = "header\n\n[attachment: big.log]\n" + ("line\n" * 30_000)
    posted = client.post(f"/api/ops/mesh/threads/swarm:{swarm_id}", json={"body": body})
    assert posted.status_code == 200
    read = client.get(f"/api/ops/mesh/threads/swarm:{swarm_id}").json()["messages"][-1]
    assert read["body"] == body.strip()
    assert read["attachments"] == [{"name": "big.log", "kind": "text"}]
    # over the cap is an explicit 400, never a silent cut
    from suijin.server.swarm import mesh_envelope

    over = client.post(f"/api/ops/mesh/threads/swarm:{swarm_id}",
                       json={"body": "x" * (mesh_envelope.BODY_CAP + 1)})
    assert over.status_code == 400 and "limit" in over.json()["error"]


def test_an_unknown_thread_is_a_404(runtime):
    for bad in ("nowhere", "mailbox:x", "swarm:"):
        response = mesh_api.mesh_thread(bad)
        assert "unknown thread" in response["error"], bad


# ── operator inject ─────────────────────────────────────────────────


def test_the_operator_inject_is_stored_audited_and_published(runtime):
    swarm_id = runtime["swarm"]["id"]
    result = mesh_api.mesh_inject(f"swarm:{swarm_id}", "operator here @agent-0001-host", publish=ops_api._publish)
    assert result["ok"] is True and result["published"] is True
    envelope = result["envelope"]
    assert envelope["from"] == "operator" and envelope["role"] == "operator"
    assert envelope["channel"] == f"swarm:{swarm_id}"
    assert "agent-0001-host" in envelope["mentions"]  # expanded at publish
    # stored in the operator's own folder first
    op_dir = mesh_channels.node_dir("swarm", swarm_id, "operator")
    assert mesh_channels.read_entries(op_dir / "mesh" / "out" / "000000.jsonl")[0]["msg_id"] == envelope["msg_id"]
    # audited as the operator
    chain = audit.read_chain(runtime["folder"])
    injected = [r for r in chain if r["action"] == "mesh.operator.inject"]
    assert len(injected) == 1 and injected[0]["actor"] == "operator"
    assert injected[0]["details"]["msg_id"] == envelope["msg_id"]
    # the live event rides the console bus as mesh.message
    topic, payload = runtime["sent"][-1]
    assert topic == f"/mesh/{swarm_id}/swarm"  # the broadcast topic every agent subscribes to
    assert payload["kind"] == "mesh.message" and payload["envelope"]["msg_id"] == envelope["msg_id"]


def test_the_inject_wakes_mentioned_members_once(runtime):
    swarm_id = runtime["swarm"]["id"]
    mesh_api.mesh_inject(f"swarm:{swarm_id}", "@everyone stand up", publish=ops_api._publish)
    wakes = mesh_mentions.take_wakes(mesh_channels.node_dir("swarm", swarm_id, "agent-0002-host"))
    assert len(wakes) == 1 and wakes[0]["from"] == "operator"
    assert mesh_mentions.take_wakes(mesh_channels.node_dir("swarm", swarm_id, "agent-0002-host")) == []


def test_an_empty_inject_is_refused(runtime):
    swarm_id = runtime["swarm"]["id"]
    assert "body is required" in mesh_api.mesh_inject(f"swarm:{swarm_id}", "  ", publish=ops_api._publish)["error"]
    assert "unknown thread" in mesh_api.mesh_inject("nowhere", "hi", publish=ops_api._publish)["error"]


def test_the_http_routes_answer(runtime):
    """The declared routes (prefix + status codes) over the real app router:
    an unknown thread is a 404 on the wire, not just in the handler."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(ops_api.router)
    client = TestClient(app)
    swarm_id = runtime["swarm"]["id"]
    assert client.get("/api/ops/mesh/rail").status_code == 200
    assert client.get("/api/ops/mesh/threads/swarm:nowhere").status_code == 404
    assert client.get(f"/api/ops/mesh/threads/swarm:{swarm_id}").status_code == 200
    posted = client.post(f"/api/ops/mesh/threads/swarm:{swarm_id}", json={"body": "over http"})
    assert posted.status_code == 200 and posted.json()["envelope"]["body"] == "over http"
    assert client.post(f"/api/ops/mesh/threads/swarm:{swarm_id}", json={"body": ""}).status_code == 400
    assert client.post("/api/ops/mesh/threads/nope", json={"body": "x"}).status_code == 404


def test_the_ws_event_shape_is_what_the_frontend_unwraps(runtime):
    """live.ts accepts the envelope itself or one level under payload.envelope;
    the bus frame is {topic, payload} with payload = {kind, envelope}."""
    swarm_id = runtime["swarm"]["id"]
    mesh_api.mesh_inject(f"swarm:{swarm_id}", "live", publish=ops_api._publish)
    _topic, payload = runtime["sent"][-1]
    frame = {"topic": _topic, "payload": payload}
    assert frame["payload"]["kind"] == "mesh.message"
    assert json.loads(json.dumps(frame))["payload"]["envelope"]["body"] == "live"
