"""The marketplace base (UPLOADS-BOXES-PLAN phase 6, WIP).

A catalog of skill/plugin entries, validated against one JSON schema. There are
no entries today and none are invented: the loader reports what it found and
what it refused, and the UI destination (the frontend's) renders the honest
empty state. This package is the contract, not a storefront.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

#: The entry kinds the marketplace knows.
KINDS = ("skill", "plugin")

#: An id is a slug: lower-case words joined by dashes.
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")

#: The catalog as shipped (empty on purpose).
CATALOG_PATH = Path(__file__).with_name("catalog.json")


def schema() -> dict:
    """The catalog JSON schema: {entries: [entry, ...]}."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Suijin marketplace catalog",
        "type": "object",
        "properties": {
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["id", "kind", "name", "version", "description"],
                    "properties": {
                        "id": {"type": "string", "pattern": _ID.pattern},
                        "kind": {"type": "string", "enum": list(KINDS)},
                        "name": {"type": "string", "minLength": 1},
                        "version": {"type": "string", "pattern": r"^\d+\.\d+\.\d+$"},
                        "description": {"type": "string", "minLength": 1},
                        "author": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "homepage": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
            }
        },
        "required": ["entries"],
    }


def validate_entry(entry) -> list[str]:
    """Every problem with one entry, as sentences. Empty = valid."""
    problems: list[str] = []
    if not isinstance(entry, dict):
        return [f"entry is {type(entry).__name__}, not an object"]
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not _ID.match(entry_id or ""):
        problems.append(f"id {entry_id!r} is not a slug (lower-case words joined by dashes)")
    kind = entry.get("kind")
    if kind not in KINDS:
        problems.append(f"kind {kind!r} is not one of {', '.join(KINDS)}")
    if not str(entry.get("name") or "").strip():
        problems.append("name is empty")
    version = str(entry.get("version") or "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        problems.append(f"version {version!r} is not MAJOR.MINOR.PATCH")
    if not str(entry.get("description") or "").strip():
        problems.append("description is empty")
    tags = entry.get("tags")
    if tags is not None and (not isinstance(tags, list) or any(not isinstance(t, str) for t in tags)):
        problems.append("tags must be a list of strings")
    return problems


def load_catalog(path: Path | None = None) -> dict:
    """The catalog at ``path`` (default: the shipped one): ``{entries, errors}``.

    A missing file is honestly empty (no entries, no error). A torn file is one
    error sentence. An invalid entry is REFUSED and named in errors — never
    dropped silently. Entries are deduped by id, the newest version winning."""
    path = Path(path) if path is not None else CATALOG_PATH
    if not path.is_file():
        return {"entries": [], "errors": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {"entries": [], "errors": [f"{path.name}: unreadable catalog ({error})"]}
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        return {"entries": [], "errors": [f"{path.name}: catalog must be {{\"entries\": [...]}}"]}
    best: dict[str, dict] = {}
    errors: list[str] = []
    for index, entry in enumerate(raw["entries"]):
        problems = validate_entry(entry)
        if problems:
            errors.append(f"entry {index} ({entry.get('id') if isinstance(entry, dict) else '?'}): " + "; ".join(problems))
            continue
        current = best.get(entry["id"])
        if current is None or _newer(entry.get("version", ""), current.get("version", "")):
            best[entry["id"]] = entry
    return {"entries": [best[k] for k in sorted(best)], "errors": errors}


def _newer(a: str, b: str) -> bool:
    return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))
