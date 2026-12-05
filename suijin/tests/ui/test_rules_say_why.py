"""Every rule told to the model says what it is for.

Operator 2026-12-05: "every rule for every tool call and stuff — AI needs to know what it's for
so it doesn't break rules." A bare imperative ("NEVER spawn one", "write_note is MANDATORY") gets
broken because the model cannot weigh it against a situation the author did not foresee. A rule
with its purpose ("…because a hunt costs real money") survives.

The check reads only the STRING CONTENT of the prompt modules (through the AST, so code and
comments are never mistaken for rules), splits it into sentences, and requires every rule
sentence to carry its purpose in the same sentence.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SOURCES = [
    "suijin/server/web/chat_operator.py",
    "suijin/server/swarm/worker_loop.py",
    "suijin/server/agent/lib/prompts/tool_registry.py",
]
RULE = re.compile(r"\b(NEVER|ALWAYS|MUST|REQUIRED|MANDATORY|ONLY|do not|don't|never|always|must|only)\b")
PURPOSE = re.compile(r"(—|because|so that|so the|so it|so one|otherwise|or the|which is why|keeps?|avoids?|prevents?|saves?|costs?|loses?|locks?|survives?)", re.I)


def _sentences(module_path: Path) -> list[str]:
    tree = ast.parse(module_path.read_text(errors="replace"))
    out: list[str] = []
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            text = node.value
            # regexes, format shards and identifiers are prose never seen by the model
            if len(text) < 25 or ("|" in text and "(" in text) or "{" in text and "}" in text and " " not in text:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
                sentence = sentence.strip()
                if RULE.search(sentence) and not PURPOSE.search(sentence):
                    out.append(sentence[:150])
    return out


@pytest.mark.parametrize("relative", SOURCES, ids=lambda value: value.rsplit("/", 1)[-1])
def test_every_rule_in_the_prompts_says_what_it_is_for(relative: str) -> None:
    violations = _sentences(ROOT / relative)
    assert not violations, "rules without a purpose (add why — the model weighs the reason):\n" + "\n".join(
        f"  {relative}: {text}" for text in violations
    )
