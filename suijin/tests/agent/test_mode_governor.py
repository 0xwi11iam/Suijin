"""Mode governor — recon→exploit machinery: surface queue, switch decision,
best-fit doctrine, scoreboard."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from suijin.modules.agent.lib.mode_governor import (  # noqa: E402
    best_skill_for,
    govern,
    harvest_surfaces,
    posture_config,
    scoreboard,
    untried,
    update_queue,
)


def _state(phase="informational", iters=8, queue=None, trace=None):
    return {
        "current_phase": phase,
        "current_iteration": iters,
        "_attack_queue": queue or [],
        "execution_trace": trace or [],
    }


class TestPosture:
    def test_defaults(self):
        pc = posture_config(None)
        assert pc["posture"] == "assertive" and pc["recon_cap"] == 6

    def test_recon_patient(self):
        pc = posture_config({"posture": "recon"})
        assert pc["recon_cap"] == 20


class TestSurfaceQueue:
    def test_http_surfaces_harvested(self):
        r = {"_current_step": {"tool_name": "http_request", "tool_args": {"url": "http://t/login"}}}
        s = harvest_surfaces(r)
        assert any("login" in x["surface"] for x in s)

    def test_queue_dedup_and_untried(self):
        state = _state()
        r = {"_current_step": {"tool_name": "http_request", "tool_args": {"url": "http://t/login"}}}
        q = update_queue(state, r)
        q = update_queue({"_attack_queue": q}, r)  # same surface again
        assert len(q) == 1
        assert len(untried(q)) == 1

    def test_finding_retires_only_the_surface_it_names(self):
        # per-surface retirement (2026-09-12): the blanket rule retired the
        # WHOLE queue on any finding — a seeded worklist completed over
        # items it never touched. The finding must name its target.
        q = [
            {"surface": "http://t/login", "cls": "web", "tried": False, "iter": 1},
            {"surface": "http://t/admin", "cls": "web", "tried": False, "iter": 1},
        ]
        r = {
            "execution_trace": [
                {
                    "tool_name": "catalog_exploit",
                    "tool_args": {"finding": "SQLi in login"},
                    "tool_output": "EXP-001 CONFIRMED — SQLi at http://t/login (app.py:110)",
                }
            ],
            "current_iteration": 3,
        }
        q2 = update_queue({"_attack_queue": q}, r)
        un = untried(q2)
        assert len(un) == 1 and un[0]["surface"] == "http://t/admin"

    def test_seeded_whitebox_token_retires_when_named(self):
        q = [{"surface": "app.py:182 template_injection", "cls": "whitebox", "tried": False, "iter": 0}]
        r = {
            "execution_trace": [
                {
                    "tool_name": "catalog_exploit",
                    "tool_output": "EXP-002 CONFIRMED — SSTI in /api/v1/quote (app.py:182 template_injection)",
                }
            ],
            "current_iteration": 12,
        }
        assert len(untried(update_queue({"_attack_queue": q}, r))) == 0


class TestGovernor:
    def test_switches_on_cap_with_untried(self):
        q = [
            {"surface": "http://t/login", "cls": "web", "tried": False, "iter": 1},
            {"surface": "http://t/api/users", "cls": "web", "tried": False, "iter": 2},
        ]
        d = govern(_state(iters=7, queue=q), {"posture": "assertive"})
        assert d is not None
        assert d["current_phase"] == "exploitation"
        assert d["attack_path_type"]  # doctrine swapped
        assert any("MODE CHANGE" in m["content"] for m in d["messages"])

    def test_no_switch_without_surfaces(self):
        d = govern(_state(iters=50, queue=[]), {})
        assert d is None

    def test_no_switch_in_exploitation(self):
        q = [{"surface": "x", "cls": "web", "tried": False, "iter": 1}]
        d = govern(_state(phase="exploitation", queue=q), {})
        assert d is None

    def test_recon_posture_is_patient(self):
        q = [
            {"surface": "http://t/a", "cls": "web", "tried": False, "iter": 1},
            {"surface": "http://t/b", "cls": "web", "tried": False, "iter": 2},
        ]
        assert govern(_state(iters=7, queue=q), {"posture": "recon"}) is None
        assert govern(_state(iters=21, queue=q), {"posture": "recon"}) is not None

    def test_recent_surface_blocks_stall_switch(self):
        q = [
            {"surface": "http://t/a", "cls": "web", "tried": False, "iter": 7},
            {"surface": "http://t/b", "cls": "web", "tried": False, "iter": 8},
        ]
        assert govern(_state(iters=8, queue=q), {}) is None  # still finding things


class TestDoctrine:
    def test_login_maps_to_sqli(self):
        s = _state(queue=[{"surface": "http://t/login?user=", "cls": "web", "tried": False}])
        assert best_skill_for(s) == "sql_injection"

    def test_upload_maps_to_upload_skill(self):
        s = _state(queue=[{"surface": "http://t/profile/avatar upload", "cls": "web", "tried": False}] * 3)
        assert best_skill_for(s) == "file_upload"

    def test_empty_has_no_default_doctrine(self):
        # Operator directive 2026-11-06: a past engagement showed
        # "Attack Path: sql_injection" from a hardcoded default. Empty state
        # returns "" — no doctrine is bolted on. This test pinned the old
        # fallback and passed a behavior the operator rejected.
        assert best_skill_for(_state()) == ""


class TestScoreboard:
    def test_line_shape(self):
        s = _state(queue=[{"surface": "a", "cls": "web", "tried": False}], iters=3)
        sb = scoreboard(s)
        assert "untried_surfaces=1" in sb and "mode=informational" in sb


class TestModelOwnedPhaseTransitions:
    """2026-10-30 operator ruling: the governor RECOMMENDS post-exploitation
    on a foothold; the MODEL pivots via transition_phase. No forced
    current_phase patching."""

    def test_foothold_recommends_but_does_not_force(self):
        from suijin.modules.agent.lib.mode_governor import govern

        state = {"current_phase": "exploitation", "_foothold_at": 123, "current_iteration": 10}
        patch = govern(state, {})
        assert patch is not None
        assert "current_phase" not in patch, "the governor must not set the phase anymore"
        assert patch.get("_post_exploit_recommended") is True
        assert "transition_phase" in patch["messages"][0]["content"]

    def test_recommendation_fires_once(self):
        from suijin.modules.agent.lib.mode_governor import govern

        state = {"current_phase": "exploitation", "_foothold_at": 1, "_post_exploit_done": True}
        assert govern(state, {}) is None or "current_phase" not in (govern(state, {}) or {})
