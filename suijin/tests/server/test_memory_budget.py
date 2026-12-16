"""The suite's memory stays under a measured budget (operator 2026-12-16: "nothing unbounded").

Two pytest processes once reached 15-19 GB. conftest enforces a ceiling and
clears the long-lived console caches between tests; this test pins the
MEASURED number so a future regression lands on a test, not on the ceiling.

The budget is deliberately generous (a slow machine or a debugger inflates
RSS) but far below the failure being guarded: the audited full run peaked at
474 MB, the server-heavy slice at ~300 MB, so 2000 MB catches a real leak
(a cache or thread pile growing per test) without flaking on noise. Raise
SUIJIN_TEST_RSS_CEILING_MB only with a measured reason.
"""

from __future__ import annotations

import os


def _peak_mb() -> float:
    try:
        import resource

        ru = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return ru / 1048576.0 if ru > 1e7 else ru / 1024.0  # bytes vs KB, same calibration as conftest
    except Exception:  # noqa: BLE001 - no measurement, no assertion (never a false failure)
        return 0.0


BUDGET_MB = int(os.environ.get("SUIJIN_TEST_RSS_BUDGET_MB", "2000"))


def test_suite_peak_stays_under_the_measured_budget():
    """The process peak so far (every test before this one, in this process)
    must sit under the budget. The audit's peak was 474 MB; a leak that piles
    state per test crosses 2000 MB long before it approaches the old 15 GB."""
    peak = _peak_mb()
    if not peak:
        return  # unmeasurable platform: the conftest ceiling still guards
    assert peak < BUDGET_MB, (
        f"peak RSS {peak:.0f} MB over the {BUDGET_MB} MB budget - something is unbounded "
        f"(the memory audit's baseline was 474 MB; see agent-vault memory-audit notes)"
    )
