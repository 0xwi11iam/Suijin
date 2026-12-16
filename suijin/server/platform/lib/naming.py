"""Naming: what the AI names is used; only mechanical safety applies.

Operator 2026-12-16: "ZERO hardcoded naming rules, let AI do it with full
knowledge." A name the model (or the operator) wrote is used VERBATIM. This
module is the one documented place that keeps a name usable on a filesystem:

- :func:`safe_name` — a display name, stripped, with characters a filesystem
  or a JSON round-trip cannot carry replaced (``/ \\ NUL`` and other control
  characters); an explicit length cap, applied only when one is asked for.
  It never cuts at a sentence, a clause or a word count: those are SEMANTIC
  rules and they are gone.
- :func:`slug` — a folder segment: lower-case, ``[a-z0-9-]`` only, collapsed
  dashes. Mechanical, not stylistic.
- :func:`unique` / :func:`fallback` — collision suffixes and the honest
  deterministic fallback (``engagement-<hex>``) for when NOTHING was given.

Every other naming helper in the tree should route here instead of carrying
its own regex.
"""

from __future__ import annotations

import os
import re

#: Characters replaced in a display name: path separators and control chars.
_UNSAFE_DISPLAY = re.compile(r"[/\\\x00-\x1f\x7f]+")

#: A display name's default cap (the longest a sidebar/title field stores).
DEFAULT_NAME_CAP = 200


def safe_name(value: str, cap: int = DEFAULT_NAME_CAP) -> str:
    """A name as written, cleaned only for mechanical safety (see module doc)."""
    text = _UNSAFE_DISPLAY.sub(" ", str(value or "")).strip()
    text = " ".join(text.split()) if "\n" in text else text
    return text[:cap]


def slug(value: str, fallback: str = "untitled", cap: int = 48) -> str:
    """A folder segment: mechanical transliteration, never a style choice."""
    s = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return (s or fallback)[:cap]


def unique(name: str, taken: set[str] | list[str], sep: str = "-") -> str:
    """``name`` or the first free ``name-2``, ``name-3`` … against ``taken``."""
    taken = set(taken or ())
    if name not in taken:
        return name
    n = 2
    while f"{name}{sep}{n}" in taken:
        n += 1
    return f"{name}{sep}{n}"


def fallback(prefix: str = "engagement") -> str:
    """The honest deterministic fallback when nothing was named:
    ``engagement-hexcode`` (operator 2026-12-16 keeps this one)."""
    return f"{prefix}-{os.urandom(4).hex()}"
