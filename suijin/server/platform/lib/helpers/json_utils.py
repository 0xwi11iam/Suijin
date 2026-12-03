"""JSON utilities for the agent orchestrator.

Ported from redamon/agentic/orchestrator_helpers/json_utils.py.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional


class DateTimeEncoder(json.JSONEncoder):
    """JSON encoder that handles datetime objects."""

    def default(self, obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        return super().default(obj)


def json_dumps_safe(obj, **kwargs) -> str:
    """JSON dumps with datetime support."""
    return json.dumps(obj, cls=DateTimeEncoder, **kwargs)


def normalize_content(content) -> str:
    """Extract text from LLM response content.

    Handles both plain strings and list-of-content-blocks formats
    (e.g. [{"type": "text", "text": "..."}]).
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return str(content)


def extract_first_object(text: str) -> Optional[str]:
    """Brace-matched FIRST complete top-level JSON object.

    Handles nested braces inside values (tool_args) and multiple
    objects (returns the first, not a greedy invalid span). Skips
    code fences naturally: the fence chars are outside the object.
    """
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        c = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_string = False
            continue
        if c == '"':
            in_string = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None  # unbalanced — caller repairs


def balanced_objects(text: str) -> list[str]:
    """Every top-level {...} block, brace-balanced and string-aware."""
    objects: list[str] = []
    depth = 0
    start = None
    in_string = escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(text[start : i + 1])
                start = None
    return objects


def extract_decision_object(text, decision_keys=("action", "tool_name", "tool"), *, fallback_any=False):
    """The decision object in a reply: fenced blocks win, else the LAST balanced one."""
    import re as _re

    def load(raw):
        try:
            value = json.loads(raw)
        except Exception:  # noqa: BLE001 — candidate screening, not control flow
            return None
        return value if isinstance(value, dict) else None

    for block in _re.findall(r"```[a-zA-Z]*\s*(.*?)\s*```", text, _re.S):
        obj = load(block)
        if obj and any(k in obj for k in decision_keys):
            return obj
    candidates = list(reversed(balanced_objects(text)))
    for raw in candidates:
        obj = load(raw)
        if obj and any(k in obj for k in decision_keys):
            return obj
    if fallback_any:
        for raw in candidates:
            obj = load(raw)
            if obj:
                return obj
    return None


def extract_json(response_text: str) -> Optional[str]:
    """Extract JSON from LLM response (may be wrapped in markdown).

    v5.1: brace-matched first-object extraction (nested tool_args
    survive; multiple objects yield the first instead of a greedy
    invalid span). Falls back to the legacy tail-repair path when
    unbalanced.
    """
    first = extract_first_object(response_text)
    if first is not None:
        try:
            json.loads(first)
            return first
        except json.JSONDecodeError:
            pass  # complete but invalid — try legacy repair below
    json_start = response_text.find("{")
    json_end = response_text.rfind("}") + 1
    if json_start >= 0 and json_end > json_start:
        return response_text[json_start:json_end]
    if json_start >= 0:
        return response_text[json_start:].removesuffix("```").rstrip()
    return None


def repair_trailing_json_delimiters(json_text: str) -> Optional[str]:
    """Close only unambiguous trailing JSON objects/arrays.

    Local models occasionally emit a complete decision but omit one or
    more final }/] characters. This scanner only closes unambiguous
    open delimiters — never inserts commas or changes values.
    """
    stack: list[str] = []
    in_string = False
    escaped = False
    matching_open = {"}": "{", "]": "["}
    closing = {"{": "}", "[": "]"}

    for char in json_text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char in closing:
            stack.append(char)
        elif char in matching_open:
            if not stack or stack[-1] != matching_open[char]:
                return None
            stack.pop()

    if in_string or not stack:
        return None

    return json_text + "".join(closing[opener] for opener in reversed(stack))
