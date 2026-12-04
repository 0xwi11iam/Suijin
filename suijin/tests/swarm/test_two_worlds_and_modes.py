"""The two worlds + real modes (operator directives 2026-11-29→30):

- "Make sure swarms and engagements are entirely separate but share certain
  things. Engagements and chats don't take on swarm work." — an agent's KIND
  (swarm | engagement | chat) decides what it may claim: a swarm agent claims
  ONLY its own swarm's lanes; engagement/chat agents claim their own first and
  may fall back to unswarmed (the pre-swarm world's) work.
- "Did the modes really apply? don't do it lazy" — the engagement mode/permissions
  ride the spawn ENV and are enforced: recon blocks state-changing requests at
  the transport; the mode lands in the worker doctrine as standing orders, with
  UNSPECIFIED = CONSERVATIVE.
- "Swarms respect m1 m2 m3 dynamic" — a brain naming a tier resolves the live
  config model at every call (model_routing alias map).
"""

import os
import sqlite3
import time

import pytest

from suijin.server.swarm import registry
from suijin.server.swarm.coordinator import SwarmCoordinator
from suijin.server.swarm.worker_loop import _mode_doctrine
from suijin.server.tools.lib import transport_guards
from suijin.server.tools.lib.model_routing import routing_note


@pytest.fixture()
def coord(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "suijin.server.swarm.coordinator.swarm_db_path",
        lambda: tmp_path / "swarm.db",
    )
    monkeypatch.setenv(registry._ROOT_ENV, str(tmp_path / "Targets"))
    c = SwarmCoordinator()
    c.start()
    yield c, tmp_path / "swarm.db"
    c.stop()


def _intent(db: sqlite3.Connection, text: str, swarm: str) -> str:
    import hashlib

    iid = "in_" + hashlib.sha1(f"{swarm}:{text}".encode()).hexdigest()[:12]
    db.execute(
        "INSERT OR IGNORE INTO intents (id, text, state, engagement, created_at, swarm) VALUES (?, ?, 'open', '', ?, ?)",
        (iid, text, time.time(), swarm),
    )
    db.commit()
    return iid


# ── the two worlds ────────────────────────────────────────────────────────────


def test_registration_records_the_kind(coord):
    c, db_path = coord
    c.register_agent("sw1", "sw1", swarm="acme", kind="swarm")
    c.register_agent("en1", "en1", swarm="acme-hunt", kind="engagement")
    db = sqlite3.connect(str(db_path), timeout=5)
    rows = dict(db.execute("SELECT id, kind FROM agents").fetchall())
    db.close()
    assert rows["sw1"] == "swarm" and rows["en1"] == "engagement"


def test_a_swarm_agent_never_claims_unswarmed_work(coord):
    c, db_path = coord
    db = sqlite3.connect(str(db_path), timeout=5)
    stray = _intent(db, "queued before the swarm existed", "")
    stray2 = _intent(db, "someone else's swarm lane", "otherco")
    db.close()
    c.register_agent("s1", "s1", swarm="acme", kind="swarm")
    got = c.claim_next_intent("s1")
    assert got is None, "a swarm agent must not take engagement-era (unswarmed) work"
    db = sqlite3.connect(str(db_path), timeout=5)
    states = dict(db.execute("SELECT id, state FROM intents").fetchall())
    db.close()
    _ = stray2
    assert states[stray] == "open", "the stray intent stays for an engagement agent"


def test_an_engagement_agent_takes_unswarmed_work(coord):
    c, db_path = coord
    db = sqlite3.connect(str(db_path), timeout=5)
    stray = _intent(db, "queued before the swarm existed", "")
    db.close()
    c.register_agent("e1", "e1", swarm="some-hunt", kind="engagement")
    got = c.claim_next_intent("e1")
    assert got and got["id"] == stray, "engagement agents keep the pre-swarm world working"


def test_a_swarm_agent_claims_only_its_own_lanes(coord):
    c, db_path = coord
    db = sqlite3.connect(str(db_path), timeout=5)
    foreign = _intent(db, "another swarm's lane", "otherco")
    own = _intent(db, "my swarm's lane", "acme")
    db.close()
    c.register_agent("s2", "s2", swarm="acme", kind="swarm")
    got = c.claim_next_intent("s2")
    assert got and got["id"] == own, "own lane first"
    db = sqlite3.connect(str(db_path), timeout=5)
    state = db.execute("SELECT state FROM intents WHERE id = ?", (foreign,)).fetchone()[0]
    db.close()
    assert state == "open", "a swarm agent never touches another swarm's lane"


# ── the modes are real ────────────────────────────────────────────────────────


def test_recon_permissions_block_mutations_at_the_transport(monkeypatch):
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_PERMISSIONS", "recon")
    monkeypatch.setattr(transport_guards, "scope_patterns", lambda: [])
    blocked = transport_guards.guard("https://target.example/api", method="POST")
    assert blocked and "permissions=recon" in blocked, "recon must refuse state-changing requests at the socket"
    allowed = transport_guards.guard("https://target.example/api", method="GET")
    assert allowed is None, "read-only actions pass"
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_PERMISSIONS", "exploitation")
    monkeypatch.setattr(transport_guards, "_check_rate", lambda host: 0.0)
    assert transport_guards.guard("https://target.example/api", method="POST") is None


def test_the_mode_doctrine_is_standing_orders(monkeypatch):
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_MODE", "bbp")
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_PERMISSIONS", "")
    doctrine = _mode_doctrine()
    assert "MODE BBP" in doctrine and "SUBMIT" in doctrine.upper()

    monkeypatch.setenv("SUIJIN_ENGAGEMENT_MODE", "vdp")
    doctrine = _mode_doctrine()
    assert "MODE VDP" in doctrine and "non-destructive" in doctrine.lower()

    monkeypatch.setenv("SUIJIN_ENGAGEMENT_MODE", "")
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_PERMISSIONS", "")
    doctrine = _mode_doctrine()
    assert "CONSERVATIVE" in doctrine.upper(), "unspecified mode = conservative standing orders"

    # Operator ruling 2026-12-02 ("no restrictions on what commands ai runs"):
    # the recon permissions block that refused state-changing work is GONE.
    # Permissions now shape nothing by prose; the mode line still applies.
    monkeypatch.setenv("SUIJIN_ENGAGEMENT_PERMISSIONS", "recon")
    doctrine = _mode_doctrine()
    assert "CONSERVATIVE" in doctrine.upper()
    assert "read-only" not in doctrine.lower()


def test_brain_tiers_resolve_the_live_config(monkeypatch):
    # m1/m2/m3 read the config AT CALL TIME — repointing model_1 moves the swarm
    monkeypatch.setenv("SUIJIN_TIER_MODEL", "")
    import suijin.modules.platform.lib.config_loader as config_loader

    monkeypatch.setattr(
        config_loader, "load_config",
        lambda: {"model_1": "zai:glm-a", "model_2": "zai:glm-b", "model_3": "zai:glm-c"},
    )
    model, provider = routing_note({}, "tier:m1")
    assert model == "zai:glm-a", f"tier:m1 resolves live model_1, got {model} ({provider})"
    model, _ = routing_note({}, "tier:m3")
    assert model == "zai:glm-c"
    # an explicit model override still wins over the tier
    monkeypatch.setenv("SUIJIN_TIER_MODEL", "zai:glm-explicit")
    model, _ = routing_note({}, "tier:m1")
    assert model == "zai:glm-explicit"
