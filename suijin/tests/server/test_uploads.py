"""Uploads: one store, one manifest, ids on the wire, read_attachment back.

The upload path is the ONLY door files enter through (agent-vault/plans/
UPLOADS-BOXES-PLAN.md, phase 1): a file lands in <workspace>/uploads/ under an
id ``<slug>-<short-hash>``, a manifest row records it atomically, and the
message carries ``[{id, name, kind}]`` instead of inline bodies - the AI reads
contents with the housekeeping ``read_attachment <id>`` tool. Everything is
against a temp workspace; nothing here is a live upload.
"""

from __future__ import annotations

import base64
import json
import threading

import pytest

from suijin.server.platform.lib import uploads


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """A temp workspace for the upload store (the real home is never touched)."""
    ws = tmp_path / ".suijin"
    ws.mkdir()
    monkeypatch.setattr(uploads, "_workspace", lambda: ws)
    return ws


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGMAAQAABQABDQottAAAAABJRU5ErkJggg=="
)


# ── storage and the manifest ────────────────────────────────────────────────────────────────


def test_an_upload_lands_under_uploads_with_an_id_and_a_manifest_row(store):
    row = uploads.save("shot.png", "image/png", _PNG, scope="chat-1")
    assert row["id"] == f"shot-{row['sha256'][:8]}"  # <slug>-<short-hash>
    assert (store / "uploads" / "shot.png").read_bytes() == _PNG  # the human name on disk
    manifest = json.loads((store / "uploads" / "manifest.json").read_text())
    entry = manifest[row["id"]]
    assert entry["original_name"] == "shot.png"
    assert entry["mime"] == "image/png"
    assert entry["bytes"] == len(_PNG)
    assert entry["sha256"] == row["sha256"]
    assert entry["scope"] == "chat-1"
    assert entry["path"].endswith("shot.png")
    assert entry["uploaded_at"].endswith("Z")


def test_the_same_name_again_is_a_new_id_with_a_suffix_and_never_overwrites(store):
    first = uploads.save("notes.txt", "text/plain", b"one", scope="chat-1")
    second = uploads.save("notes.txt", "text/plain", b"two", scope="chat-1")
    assert first["id"] != second["id"]
    assert second["id"].startswith("notes-") and second["path"].endswith("notes-2.txt")
    assert (store / "uploads" / "notes.txt").read_bytes() == b"one"  # untouched
    assert (store / "uploads" / "notes-2.txt").read_bytes() == b"two"
    manifest = json.loads((store / "uploads" / "manifest.json").read_text())
    assert set(manifest) == {first["id"], second["id"]}


def test_the_manifest_write_is_atomic(tmp_path, store, monkeypatch):
    """A crash mid-write never leaves a half manifest: the write is temp + os.replace."""
    import os as os_module

    uploads.save("a.txt", "text/plain", b"a", scope="chat-1")
    before = (store / "uploads" / "manifest.json").read_text()
    real_replace = os_module.replace
    calls: list[tuple] = []

    def boom(src, dst):
        calls.append((src, dst))
        raise OSError("disk full")

    monkeypatch.setattr(uploads.os, "replace", boom)
    with pytest.raises(uploads.UploadError):
        uploads.save("b.txt", "text/plain", b"b", scope="chat-1")
    monkeypatch.setattr(uploads.os, "replace", real_replace)
    # the manifest is exactly what it was: no b entry, still valid JSON
    assert (store / "uploads" / "manifest.json").read_text() == before
    assert json.loads(before) and len(json.loads(before)) == 1
    assert calls, "the atomic replace is the write"


def test_concurrent_saves_never_lose_a_manifest_row(store):
    rows: list[dict] = []
    lock = threading.Lock()

    def save(i: int) -> None:
        row = uploads.save(f"f{i}.txt", "text/plain", f"body {i}".encode(), scope="chat-1")
        with lock:
            rows.append(row)

    threads = [threading.Thread(target=save, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    manifest = json.loads((store / "uploads" / "manifest.json").read_text())
    assert len(rows) == 8 and set(manifest) == {r["id"] for r in rows}


# ── sanitization: a refusal is a sentence, never a silent skip ─────────────────────────────


@pytest.mark.parametrize("name", [
    "../../etc/passwd",
    "..\\..\\windows\\system32",
    "dir/sub/file.txt",
    "bad\x00name.txt",
    "bell\x07.txt",
    "",
    " . . ",
])
def test_traversal_and_control_characters_in_the_name_are_refused(store, name):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.save(name, "text/plain", b"x", scope="chat-1")
    assert "name" in str(refused.value)


def test_a_clean_name_still_gets_normalised_not_refused(store):
    row = uploads.save("my report (final).md", "text/markdown", b"# hi", scope="chat-1")
    assert row["original_name"] == "my report (final).md"
    assert row["path"].endswith("my-report-final.md")  # the on-disk slug is safe


def test_text_that_is_not_utf8_is_refused(store):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.save("latin.txt", "text/plain", b"caf\xe9", scope="chat-1")
    assert "UTF-8" in str(refused.value)


def test_an_image_that_does_not_decode_is_refused(store):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.save("fake.png", "image/png", b"not really a png", scope="chat-1")
    assert "image" in str(refused.value).lower()


def test_a_broken_image_in_a_lying_content_type_is_caught(store):
    """The MIME header is the client's word; the bytes decide."""
    with pytest.raises(uploads.UploadError):
        uploads.save("really.txt", "image/png", b"plain text pretending", scope="chat-1")


def test_a_disallowed_type_is_refused_with_its_name(store):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.save("x.zip", "application/zip", b"PK\x03\x04", scope="chat-1")
    assert "application/zip" in str(refused.value)


# ── caps ───────────────────────────────────────────────────────────────────────────────────


def test_a_file_over_ten_megabytes_is_refused(store):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.save("big.txt", "text/plain", b"x" * (uploads.MAX_FILE_BYTES + 1), scope="chat-1")
    assert "10 MB" in str(refused.value)


def test_more_than_ten_attachments_in_one_message_is_refused():
    with pytest.raises(uploads.UploadError) as refused:
        uploads.check_batch([{"id": f"f{i}", "name": "f", "kind": "text"} for i in range(uploads.MAX_PER_MESSAGE + 1)])
    assert "10" in str(refused.value)


def test_ten_exactly_is_allowed():
    uploads.check_batch([{"id": f"f{i}", "name": "f", "kind": "text"} for i in range(uploads.MAX_PER_MESSAGE)])


# ── reading back: the same bytes, the same words ──────────────────────────────────────────


def test_read_attachment_round_trips_text(store):
    row = uploads.save("hello.py", "text/x-python", "print('hi')\n".encode(), scope="chat-1")
    got = uploads.read(row["id"])
    assert got["kind"] == "text"
    assert got["text"] == "print('hi')\n"
    assert got["name"] == "hello.py"


def test_read_attachment_returns_an_image_block_for_an_image(store):
    row = uploads.save("shot.png", "image/png", _PNG, scope="chat-1")
    got = uploads.read(row["id"])
    assert got["kind"] == "image"
    assert got["block"] == {"type": "image", "mediaType": "image/png",
                            "data": base64.b64encode(_PNG).decode(), "name": "shot.png"}


def test_read_attachment_of_an_unknown_id_is_a_sentence(store):
    with pytest.raises(uploads.UploadError) as refused:
        uploads.read("nope-00000000")
    assert "nope-00000000" in str(refused.value)


def test_a_manifest_path_that_escapes_uploads_is_refused_on_read(store, monkeypatch):
    """A tampered manifest row must not turn read_attachment into an arbitrary file reader."""
    row = uploads.save("ok.txt", "text/plain", b"fine", scope="chat-1")
    manifest_path = store / "uploads" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest[row["id"]]["path"] = "../../../etc/hosts"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(uploads.UploadError):
        uploads.read(row["id"])


# ── the next-turn notification ────────────────────────────────────────────────────────────


def test_the_notification_lists_new_ids_once(store):
    a = uploads.save("a.txt", "text/plain", b"a", scope="chat-1")
    b = uploads.save("b.txt", "text/plain", b"b", scope="chat-1")
    note = uploads.take_notification("chat-1")
    assert note is not None
    assert "Operator has uploaded the following attachments, file ids:" in note["text"]
    assert a["id"] in note["text"] and b["id"] in note["text"]
    assert uploads.take_notification("chat-1") is None  # delivered once


def test_another_scope_keeps_its_own_notification(store):
    uploads.save("a.txt", "text/plain", b"a", scope="chat-1")
    uploads.save("b.txt", "text/plain", b"b", scope="chat-2")
    first = uploads.take_notification("chat-1")
    second = uploads.take_notification("chat-2")
    assert "a-" in first["text"] and "b-" not in first["text"]
    assert "b-" in second["text"] and "a-" not in second["text"]


def test_a_upload_that_fails_never_notifies(store):
    with pytest.raises(uploads.UploadError):
        uploads.save("x.zip", "application/zip", b"PK", scope="chat-1")
    assert uploads.take_notification("chat-1") is None


def test_the_notification_carries_the_readable_items_too(store):
    a = uploads.save("a.txt", "text/plain", b"a", scope="chat-1")
    note = uploads.take_notification("chat-1")
    assert note["items"] == [{"id": a["id"], "name": "a.txt", "kind": "text"}]
