"""Wave 2 batch 1: dead-end detector, payload escalation, confidence, profiles."""

from suijin.modules.agent.lib.profiles import PROFILES, get_profile, profile_directive
from suijin.modules.agent.lib.supervisor import _confidence_from_decision

# TestDeadEnd + TestPayloadEscalation RETIRED 2026-12-07: their detectors
# belonged to the retired coach sweep (no production callers).


def _step(tool, ok=True, args=""):
    return {"tool_name": tool, "success": ok, "tool_args": args}


class TestConfidence:
    def test_normalization(self):
        assert _confidence_from_decision({"confidence": "Verified"}) == "verified"
        assert _confidence_from_decision({"confidence": "likely"}) == "probable"
        assert _confidence_from_decision({"confidence": "maybe"}) == "suspected"
        assert _confidence_from_decision({}) == "probable"  # unclaimed default


class TestProfiles:
    def test_all_profiles_shape(self):
        for name, p in PROFILES.items():
            assert p["directive"] and "OPERATING PROFILE" in p["directive"]
            assert isinstance(p["pacing_delay_s"], (int, float))

    def test_selection(self):
        assert get_profile({"adversary_profile": "stealth_apt"})["pacing_delay_s"] == 2.0
        assert get_profile({}) is None
        assert profile_directive({}) == ""
        assert "stealth" in profile_directive({"adversary_profile": "stealth_apt"})
