"""Small platform helpers shared by every layer: best-effort spans and stamps.

best_effort: a bare `except Exception: pass` around anything that changes state
(a save, an audit append, a session write, a path rewrite) hides a NameError
for weeks. Where the swallow IS deliberate - never let a cosmetic step take the
run down - it still has to leave a trace: `best_effort("what was attempted")`
logs at DEBUG with the traceback and carries on.

now_iso: the ONE UTC timestamp format. console_api, ops_api, dispatch and
chat_operator each carried a near-copy of this one-liner (ledgered debt);
they now all import it here (rule 4 - one opinion per mechanism).
"""

from __future__ import annotations

import contextlib
import logging

logger = logging.getLogger("suijin.best-effort")


@contextlib.contextmanager
def best_effort(what: str):
    """Run the block; on ANY failure log it at debug with the traceback and continue.

    Use only where the failure is genuinely acceptable - the log line is the
    honest degradation the operator can find when something looks missing.
    """
    try:
        yield
    except Exception:  # noqa: BLE001 - best-effort by contract; the debug log is the trace
        logger.debug("best-effort step failed: %s", what, exc_info=True)


def now_iso(ms: bool = False) -> str:
    """UTC now as the journal's ISO stamp: 'YYYY-MM-DDTHH:MM:SSZ' (or with
    milliseconds when `ms`). One implementation for every writer."""
    import time

    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    if not ms:
        return stamp + "Z"
    return stamp + f".{int((time.time() % 1) * 1000):03d}Z"
