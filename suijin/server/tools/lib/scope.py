"""Per-agent dispatch scope.

Dispatch keeps process-wide ledger state: the repeat guard (three identical
failures block a call), the action cache (an identical call returns the
previous result), and the fetched-authorization-page set. Inline swarm agents
are THREADS of one coordinator process, so a ledger keyed by (tool, args)
alone let one agent's cached result — or one agent's blocked call — reach a
different agent working a different target. Audit 2026-12-02 found all three
leaking across engagements.

The scope is a ContextVar, not a global:

- every agent thread sets its own scope at the top of its turn, so threads do
  not inherit one another's value;
- ``asyncio.to_thread`` copies the context, so a tool call dispatched from the
  graph node keeps the scope of the state that asked for it;
- nothing is reset on the way out by a different thread than the one that set
  it.

Ledger keys are built with ``scoped_key``, so isolation is a property of the
key, not a discipline every new caller has to remember.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar

_SCOPE: ContextVar[str] = ContextVar("suijin_scope", default="")

#: The scope used when nothing set one — single-engagement CLI work, tests.
DEFAULT_SCOPE = "local"


def get_scope() -> str:
    """The current dispatch scope (never empty)."""
    return _SCOPE.get() or DEFAULT_SCOPE


@contextlib.contextmanager
def scope(name: str):
    """Run the block under ``name``; restore the previous scope after.

    ``name`` is free-form but must identify the working identity: an
    engagement, a swarm agent, or a chat session. Empty names fall back to
    the default scope rather than creating an anonymous bucket.
    """
    token = _SCOPE.set(str(name or "").strip() or DEFAULT_SCOPE)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def scoped_key(*parts: object) -> str:
    """A ledger key that cannot collide across scopes."""
    return "|".join([get_scope(), *(str(p) for p in parts)])
