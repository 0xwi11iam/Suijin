"""The hunt clock and the spend cap: what Create Swarm stores is what gets enforced.

LEADER-HUNT-CLOCK-PLAN: the definition's time limit arms when the swarm LAUNCHES
(not when the form was filled), pause time does not count, extensions add, and
at zero the swarm is marked expired and its agents stopped with a chain record.
Spend is the provider-reported tally per swarm against the cap, priced by the
ONE models.dev-backed price table (never invented numbers). Settings keys exist
and the live config changes them.
"""

from __future__ import annotations

import json
import time

import pytest

from suijin.server.swarm import hunt_clock


def _definition(tmp_path, monkeypatch, *, brain=None, status="running", swarm_id="swarm-test-1"):
    """A swarm definition on disk plus a registry rooted at tmp (no real home)."""
    from suijin.server.swarm import registry

    monkeypatch.setattr(registry, "targets_root", lambda: tmp_path / "Targets")
    folder = tmp_path / "Targets" / "general" / "swarms" / "demo"
    folder.mkdir(parents=True)
    data = {
        "id": swarm_id,
        "target": "general",
        "title": "demo",
        "status": status,
        "brain": brain or {},
        "agents": {"host": 2, "boxed": 0},
        "folder": "demo",
    }
    (folder / "swarm.json").write_text(json.dumps(data))
    return data, folder


# ── the clock's arithmetic ────────────────────────────────────────────────────────────────


class TestClockArithmetic:
    def test_arms_at_launch_and_counts_down(self):
        clock = hunt_clock.arm({"time_limit": "1h"}, now=1000.0)
        assert clock["limit_s"] == 3600 and clock["armed_at"] == 1000.0
        assert clock["paused_ms"] == 0 and clock["extensions_s"] == 0
        assert hunt_clock.remaining(clock, now=1000.0 + 600) == 3000
        assert hunt_clock.remaining(clock, now=1000.0 + 3600) == 0

    def test_pause_time_does_not_count_against_the_limit(self):
        clock = hunt_clock.arm({"time_limit": "1h"}, now=1000.0)
        hunt_clock.paused(clock, now=1600.0)  # 10 min in, pause starts
        hunt_clock.resumed(clock, now=2200.0)  # 10 more min pass paused
        # 20 min elapsed wall, 10 min counted
        assert hunt_clock.remaining(clock, now=2200.0) == 3600 - 600
        assert clock["paused_ms"] == 600_000

    def test_extensions_add(self):
        clock = hunt_clock.arm({"time_limit": "1h"}, now=1000.0)
        hunt_clock.extend(clock, 1800)
        assert hunt_clock.remaining(clock, now=1000.0 + 3000) == 2400

    def test_no_limit_means_no_clock(self):
        clock = hunt_arm_none = hunt_clock.arm({"time_limit": "none"}, now=1000.0)
        assert clock is None or clock.get("limit_s") in (0, None)
        assert hunt_clock.remaining(hunt_arm_none, now=999999) is None

    def test_a_still_running_pause_counts_now(self):
        clock = hunt_clock.arm({"time_limit": "1h"}, now=1000.0)
        hunt_clock.paused(clock, now=1000.0 + 1200)  # paused 20 min in, never resumed
        assert hunt_clock.remaining(clock, now=1000.0 + 1800) == 3600 - 1200

    @pytest.mark.parametrize("value,seconds", [
        ("1h", 3600), ("2h", 7200), ("4h", 14400), ("8h", 28800), ("12h", 43200),
        ("24h", 86400), ("48h", 172800), ("7d", 604800), ("90m", 5400), ("3600", 3600),
    ])
    def test_the_stored_limit_reads_as_seconds(self, value, seconds):
        assert hunt_clock.limit_seconds(value) == seconds


# ── the referee: expiry is real ───────────────────────────────────────────────────────────


class TestReferee:
    def test_an_expired_swarm_is_marked_and_its_agents_stopped_with_a_chain_record(self, tmp_path, monkeypatch):
        data, folder = _definition(tmp_path, monkeypatch, brain={"time_limit": "1h"})
        data["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=time.time() - 7200)  # 2h ago
        (folder / "swarm.json").write_text(json.dumps(data))
        stopped: list[str] = []
        monkeypatch.setattr(hunt_clock, "_stop_swarm", lambda swarm_id: stopped.append(swarm_id) or 3)
        result = hunt_clock.referee(now=time.time())
        assert result and any(r["swarm"] == "swarm-test-1" and r["event"] == "expired" for r in result)
        after = json.loads((folder / "swarm.json").read_text())
        assert after["status"] == "expired" and after["clock"]["expired_at"]
        assert stopped == ["swarm-test-1"]
        from suijin.server.swarm import audit

        chain = audit.read_chain(folder)
        assert any(r.get("action") == "swarm.expired" for r in chain)

    def test_a_running_swarm_with_time_left_is_untouched(self, tmp_path, monkeypatch):
        data, folder = _definition(tmp_path, monkeypatch, brain={"time_limit": "1h"})
        data["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=time.time())
        (folder / "swarm.json").write_text(json.dumps(data))
        stopped: list[str] = []
        monkeypatch.setattr(hunt_clock, "_stop_swarm", lambda swarm_id: stopped.append(swarm_id) or 0)
        hunt_clock.referee(now=time.time())
        assert stopped == []
        assert json.loads((folder / "swarm.json").read_text())["status"] == "running"

    def test_a_paused_swarm_is_held_not_expired_while_paused(self, tmp_path, monkeypatch):
        """Pause freezes the clock: a swarm paused since before zero has time left."""
        data, folder = _definition(tmp_path, monkeypatch, brain={"time_limit": "1h"}, status="paused")
        data["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=time.time() - 7200)
        hunt_clock.paused(data["clock"], now=time.time() - 7100)
        (folder / "swarm.json").write_text(json.dumps(data))
        stopped: list[str] = []
        monkeypatch.setattr(hunt_clock, "_stop_swarm", lambda swarm_id: stopped.append(swarm_id) or 0)
        hunt_clock.referee(now=time.time())
        assert stopped == []  # 100s of counted time only

    def test_the_referee_expires_exactly_once(self, tmp_path, monkeypatch):
        data, folder = _definition(tmp_path, monkeypatch, brain={"time_limit": "1h"})
        data["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=time.time() - 7200)
        (folder / "swarm.json").write_text(json.dumps(data))
        stopped: list[str] = []
        monkeypatch.setattr(hunt_clock, "_stop_swarm", lambda swarm_id: stopped.append(swarm_id) or 0)
        hunt_clock.referee(now=time.time())
        hunt_clock.referee(now=time.time())
        assert stopped == ["swarm-test-1"]  # the second tick finds it not running

    def test_the_leader_briefing_line_reads_the_time_left(self, tmp_path, monkeypatch):
        data, folder = _definition(tmp_path, monkeypatch, brain={"time_limit": "1h"})
        data["clock"] = hunt_clock.arm({"time_limit": "1h"}, now=time.time() - 600)
        (folder / "swarm.json").write_text(json.dumps(data))
        line = hunt_clock.briefing_line("swarm-test-1", now=time.time())
        left = hunt_clock.remaining(data["clock"], now=time.time())
        assert f"{left // 60}m" in line and "left" in line  # ~50m, the real remaining
        assert "no time limit" in hunt_clock.briefing_line("swarm-unknown", now=time.time())


# ── spend: the provider-reported tally against the cap ───────────────────────────────────


class TestSpend:
    def test_usage_sums_per_swarm_and_checks_the_cap(self, tmp_path, monkeypatch):
        ledger = tmp_path / "spend.jsonl"
        monkeypatch.setattr(hunt_clock, "_spend_path", lambda: ledger)
        hunt_clock.record_spend("swarm-a", "zai", "glm-5.3", 1_000_000, 500_000)
        hunt_clock.record_spend("swarm-a", "zai", "glm-5.3", 1_000_000, 0)
        hunt_clock.record_spend("swarm-b", "zai", "glm-5.3", 9_000_000, 0)
        a = hunt_clock.spent_usd("swarm-a")
        b = hunt_clock.spent_usd("swarm-b")
        assert a > 0 and b > a
        assert hunt_clock.over_budget("swarm-a", cap_usd=a + 1) is False
        assert hunt_clock.over_budget("swarm-a", cap_usd=a / 2) is True

    def test_prices_come_from_the_one_table_never_invented(self, tmp_path, monkeypatch):
        ledger = tmp_path / "spend.jsonl"
        monkeypatch.setattr(hunt_clock, "_spend_path", lambda: ledger)
        from suijin.server.providers.lib import _price_for
        from suijin.server.providers.lib import model_meta as mm

        monkeypatch.setattr(mm, "_catalog", lambda: None)  # offline: the fallback table answers
        hunt_clock.record_spend("swarm-a", "deepseek", "deepseek-v4-flash", 1_000_000, 1_000_000)
        in_rate, out_rate = _price_for("deepseek-v4-flash", provider="deepseek")
        assert abs(hunt_clock.spent_usd("swarm-a") - (in_rate + out_rate)) < 1e-9

    def test_an_unknown_model_is_priced_by_the_shared_fallback_and_flagged(self, tmp_path, monkeypatch):
        ledger = tmp_path / "spend.jsonl"
        monkeypatch.setattr(hunt_clock, "_spend_path", lambda: ledger)
        from suijin.server.providers.lib import model_meta as mm

        monkeypatch.setattr(mm, "_catalog", lambda: None)
        hunt_clock.record_spend("swarm-a", "x", "mystery-model", 1_000_000, 0)
        assert hunt_clock.spent_usd("swarm-a") > 0  # the shared DEFAULT_RATE, never zero
        entry = json.loads(ledger.read_text().splitlines()[-1])
        assert entry["priced"] is False  # honest: approximate

    def test_a_swarm_over_its_cap_is_stopped_by_the_referee(self, tmp_path, monkeypatch):
        data, folder = _definition(tmp_path, monkeypatch, brain={"spend_cap": "0.000001"})
        ledger = tmp_path / "spend.jsonl"
        monkeypatch.setattr(hunt_clock, "_spend_path", lambda: ledger)
        hunt_clock.record_spend("swarm-test-1", "zai", "glm-5.3", 1_000_000, 0)
        stopped: list[str] = []
        monkeypatch.setattr(hunt_clock, "_stop_swarm", lambda swarm_id: stopped.append(swarm_id) or 2)
        hunt_clock.referee(now=time.time(), spend=True)
        assert stopped == ["swarm-test-1"]
        after = json.loads((folder / "swarm.json").read_text())
        assert after["status"] == "expired"
        from suijin.server.swarm import audit

        assert any(r.get("action") == "swarm.spend_exceeded" for r in audit.read_chain(folder))

    def test_the_budget_settings_keys_are_real_config(self, tmp_path, monkeypatch):
        from suijin.server.platform.lib import config_loader

        cfg_path = tmp_path / "config.json"
        monkeypatch.setattr(config_loader, "CONFIG_PATH", cfg_path)
        assert config_loader._write_config({"hunt_time_limit": "2h", "hunt_spend_cap_usd": 5})
        loaded = config_loader.load_config()
        assert loaded["hunt_time_limit"] == "2h" and loaded["hunt_spend_cap_usd"] == 5
        # the settings are actually consulted: a definition with no brain values takes them
        assert hunt_clock.limit_seconds(hunt_clock.effective_time_limit({})) == 7200
        assert hunt_clock.effective_spend_cap({}) == 5.0
