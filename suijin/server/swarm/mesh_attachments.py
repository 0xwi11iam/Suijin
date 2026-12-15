"""Attachments ride the mesh body inline (operator 2026-12-15).

The console composer sends the typed text plus, for each file, one block::

    [attachment: <name>]
    <content>

blocks joined by blank lines (``server/web/console-ui/src/mesh/mesh-composer.tsx``
``composeBody``), where ``content`` is the file's text or, for an image, its
data URL (``data:image/<type>;base64,...``). The POST body stays ``{body}``:
there is no separate field and no second endpoint, so the BODY is always
stored whole and this module only READS it.

:func:`parse` is that read: the attachment blocks as ``[{name, kind}]``
(``kind`` is ``text`` or ``image``), for the rail/thread API to expose beside
the unchanged body. A line that merely looks like a block opener but carries
no content is not an attachment, and brackets in ordinary prose are left
alone.

:func:`for_model` is the honest hand-off to a model: text attachments are
already in the body (nothing to do), an image the model cannot read is not
handed over as picture data, and the block itself stays in the body so the
text around it is never lost.
"""

from __future__ import annotations

import re

#: one block opener, alone on its line: ``[attachment: name]``
OPENER = re.compile(r"^\[attachment:\s*(?P<name>[^\]\n]+?)\s*\]\s*$")
#: a data URL the composer produces for an image attachment
IMAGE_DATA_URL = re.compile(r"^data:image/[A-Za-z0-9.+-]+;base64,")
KIND_TEXT = "text"
KIND_IMAGE = "image"


def _kind_of(content: str) -> str:
    return KIND_IMAGE if IMAGE_DATA_URL.match(content.lstrip()) else KIND_TEXT


def parse(body: str) -> list[dict]:
    """Every attachment block in ``body``: ``[{name, kind}]``, in order.

    A block is an opener line with at least one non-blank content line before
    the next opener or the end; its kind is decided by that content (an image
    data URL → ``image``, anything else → ``text``). Names are deduped by
    first appearance with their kind kept.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for block in _blocks(body):
        if block["name"] in seen:
            continue
        seen.add(block["name"])
        out.append({"name": block["name"], "kind": block["kind"]})
    return out


def images(body: str) -> list[dict]:
    """The image blocks of ``body`` as ``[{name, data_url}]`` (data URL whole)."""
    return [
        {"name": block["name"], "data_url": block["content"]}
        for block in _blocks(body)
        if block["kind"] == KIND_IMAGE
    ]


def _blocks(body: str) -> list[dict]:
    """The blocks with their content kept: ``[{name, kind, content}]``."""
    lines = str(body or "").splitlines()
    out: list[dict] = []
    index = 0
    while index < len(lines):
        match = OPENER.match(lines[index])
        index += 1
        if not match:
            continue
        content: list[str] = []
        while index < len(lines) and not OPENER.match(lines[index]):
            content.append(lines[index])
            index += 1
        joined = "\n".join(content).strip("\n")
        if not joined.strip():
            continue
        out.append({"name": match.group("name").strip(), "kind": _kind_of(joined), "content": joined})
    return out


def for_model(body: str, reads_images: bool) -> tuple[list[dict], list[str]]:
    """What a model may receive from one mesh body, and which images it did not get.

    Returns ``(image_blocks, dropped_names)``: the image blocks as
    ``[{type: image, mediaType, data, name}]`` (the console's own read-back
    shape) when the model reads pictures, else none. The body itself is
    never altered here: text attachments and the blocks' labels stay in it,
    so a model that cannot read an image still reads every word around it.
    """
    found = images(body)
    if not found:
        return [], []
    if not reads_images:
        return [], [item["name"] for item in found]
    blocks: list[dict] = []
    dropped: list[str] = []
    for item in found:
        header, _, data = item["data_url"].partition(",")
        media = header[len("data:"):].split(";", 1)[0]
        if not data:
            dropped.append(item["name"])
            continue
        blocks.append({"type": "image", "mediaType": media or "image/png", "data": data, "name": item["name"]})
    return blocks, dropped
