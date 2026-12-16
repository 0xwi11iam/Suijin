"""The swarm coordinator — work distribution, health, shared state (2026-11-05).

Runs as `suijin swarm start`. One process. Hosts:
  - the message bus (BusBroker)
  - the shared engagement database (SQLite WAL)
  - work assignment (intents → agents)
  - health monitoring (heartbeat timeouts → requeue intents)
  - per-target rate limiting (across ALL agents)

This is the brain that lets 100 agents work as one system.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time
from pathlib import Path  # the swarm_db_path() annotation (lazy, but typed)

from suijin.server.mesh.bus import BusBroker, BusClient

# ── the shared database (SQLite WAL) ──────────────────────────────────

SWARM_SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    identity TEXT NOT NULL,
    joined_at REAL,
    last_heartbeat REAL,
    current_intent TEXT,
    status TEXT DEFAULT 'active',
    swarm TEXT DEFAULT 'default',
    kind TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS intents (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    state TEXT DEFAULT 'open',
    agent_id TEXT,
    engagement TEXT,
    parent_fact TEXT,
    claimed_at REAL,
    completed_at REAL,
    created_at REAL,
    swarm TEXT DEFAULT 'default'
);
CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    evidence TEXT,
    asset_id TEXT,
    agent_id TEXT,
    observed BOOLEAN DEFAULT 1,
    confidence REAL DEFAULT 0.8,
    engagement TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    title TEXT,
    status TEXT DEFAULT 'pending',
    severity TEXT DEFAULT 'info',
    exchange_ids TEXT,
    agent_id TEXT,
    engagement TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS rate_limits (
    host TEXT PRIMARY KEY,
    tokens REAL,
    last_refill REAL,
    max_per_sec REAL DEFAULT 10.0
);
"""


def swarm_db_path() -> Path:
    from suijin.server.platform.lib.workspace import base_dir  # local: no module-level circularity

    d = base_dir() / "swarm"
    d.mkdir(parents=True, exist_ok=True)
    return d / "swarm.db"


class _LockedDB:
    """One sqlite connection, many threads (field 2026-12-06, review): the
    connection is created with check_same_thread=False and shared by the bus
    listener, the health loop and every inline agent — concurrent statement
    use raises ProgrammingError, which the per-call-site suppress swallowed,
    silently dropping claims, heartbeats and fact writes. One re-entrant lock
    around every statement makes the shared connection safe. The db-level
    stale sweep keeps its own per-cycle connection — its documented contract."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._lock = threading.RLock()

    def execute(self, sql: str, parameters: tuple = ()):
        with self._lock:
            return self._conn.execute(sql, parameters)

    def executescript(self, script: str):
        with self._lock:
            return self._conn.executescript(script)

    def commit(self):
        with self._lock:
            return self._conn.commit()

    def rollback(self):
        with self._lock:
            return self._conn.rollback()

    def close(self):
        with self._lock:
            return self._conn.close()

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


class SwarmCoordinator:
    """The coordinator process — `suijin swarm start`."""

    #: inline agents heartbeat on this cadence (well under the 15s health timeout)
    INLINE_HB_S = 5.0

    def __init__(self, bus_port: int = 0):
        # bus.listen (config): default 127.0.0.1 — safe. Set "0.0.0.0" or a
        # LAN ip to let REMOTE suijins join the swarm's bus (operator
        # directive: box, local, and remote all move data through the bus
        # to the host). Remote agents then spawn with
        # --coordinator <this-host-ip>:<port>.
        _listen = "127.0.0.1"
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config

            _listen = str((load_config() or {}).get("bus", {}).get("listen") or "127.0.0.1")
        self.bus = BusBroker(port=bus_port, host=_listen)
        self._db: _LockedDB | None = None
        self._running = False
        self._health_thread: threading.Thread | None = None
        self._last_work_ts = time.time()
        self._autopilot_last = 0.0
        self._done_last = 0.0
        self._heartbeat_timeout = 15.0  # seconds without heartbeat = dead
        self._agents: dict[str, dict] = {}  # id → {identity, last_hb, intent}
        # RESOURCE GOVERNOR (2026-11-05): shared process pool + disk batcher
        from suijin.server.swarm.governor import DiskBatcher, ProcessPool

        self.pool = ProcessPool()
        self.batcher = DiskBatcher()

    @property
    def port(self) -> int:
        return self.bus.port

    def start(self):
        """Start the bus, database, governor, and health monitoring.
        Also subscribes to /swarm/status to auto-register agents."""
        self.bus.start()
        self._db = self._open_db()
        # two-worlds migration (2026-11-29): agents.kind on databases born before it
        with contextlib.suppress(sqlite3.Error):
            self._db.execute("ALTER TABLE agents ADD COLUMN kind TEXT DEFAULT ''")
            self._db.commit()
        self.pool.start()
        self.batcher.start()

        # AUTO-REGISTER: listen for agent_joined and heartbeat on the bus
        # and keep the database in sync — this is what `suijin swarm status`
        # reads. Without this, agents connect to the bus but never appear.
        self._bus_listener = _BusEventListener(self)
        self._bus_listener.start()

        # THE MESH BRIDGE — one group chat across EVERY node type
        # (operator directive: local, boxed, swarm, swarm-boxed). The
        # mesh is file-based (gc.log) + loopback wires: boxes cannot see
        # it natively. The bridge carries gc.log lines onto /mesh/chat
        # (bus-connected agents: host, boxed, remote) and lands bus
        # publishes back into gc.log (engagement agents + audit) — with
        # a source tag so the two directions never loop.
        with contextlib.suppress(Exception):
            self._mesh_bridge = _MeshBridge(self)
            self._mesh_bridge.start()

        # subscribe to swarm control topics
        self.bus._route("/swarm/status", {"event": "coordinator_started", "port": self.bus.port})

        self._running = True
        self._health_thread = threading.Thread(target=self._health_loop, daemon=True, name="swarm-health")
        self._health_thread.start()

        # write the port file for discovery
        from suijin.server.mesh.bus import bus_port_file

        with contextlib.suppress(OSError):
            bus_port_file().parent.mkdir(parents=True, exist_ok=True)
            bus_port_file().write_text(str(self.bus.port))

    def stop(self):
        # EVERY STARTED THREAD STOPS HERE (memory audit 2026-12-16): the bus
        # listener, mesh bridge and health loop are daemons, so a stopped
        # coordinator used to leave them running forever holding their sockets
        # and loop state (a suite run peaked at 257 live threads this way).
        self._running = False
        for helper in (getattr(self, "_bus_listener", None), getattr(self, "_mesh_bridge", None)):
            with contextlib.suppress(Exception):
                if helper is not None:
                    helper.stop()
        with contextlib.suppress(Exception):
            if self._health_thread is not None:
                self._health_thread.join(timeout=2.0)
        self.bus.stop()
        self.pool.stop()
        self.batcher.stop()
        with contextlib.suppress(Exception):
            if self._db:
                self._db.close()

    def _open_db(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(swarm_db_path()), timeout=10, check_same_thread=False)
        # journal mode is PERSISTENT — set once here, guarded (a busy db
        # at restart must never crash the boot). DELETE, not WAL: the WAL
        # index (-shm) needs shared memory that BREAKS across the
        # container mount boundary (disk I/O error under concurrent
        # host+box writes, proven by the hammer test, 2026-11-06).
        with contextlib.suppress(sqlite3.OperationalError):
            db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(SWARM_SCHEMA)
        # migrate: the swarm column is read everywhere but was historically
        # added out-of-tree — create it for dbs born without it
        with contextlib.suppress(sqlite3.Error):
            db.execute("ALTER TABLE agents ADD COLUMN swarm TEXT DEFAULT 'default'")
        with contextlib.suppress(sqlite3.Error):
            db.execute("ALTER TABLE intents ADD COLUMN swarm TEXT DEFAULT 'default'")
        db.commit()
        return _LockedDB(db)

    # ── work assignment ──────────────────────────────────────────

    def _run_inline_agent(self, identity: str, swarm: str = "default"):
        """A full agent work loop running INSIDE the coordinator's process.
        Shares the interpreter (one import of all tools), but has its own
        intent, its own LLM calls, its own tool execution. Same power as a
        separate process, 1/25th the memory."""
        print(f"[{identity}] inline agent started (swarm: {swarm})", flush=True)
        # HEARTBEAT THREAD (field 2026-12-06, review): this loop only wrote
        # last_hb at register time — the health loop's 15s timeout declared a
        # LIVE agent dead, requeued its running intent, and a second agent
        # double-executed it. A tiny timer thread heartbeats while the loop
        # lives, including through long execute_intent calls.
        hb_stop = threading.Event()

        def _heartbeat() -> None:
            while not hb_stop.wait(self.INLINE_HB_S):
                self.heartbeat(identity)

        hb = threading.Thread(target=_heartbeat, daemon=True, name=f"hb-{identity}")
        hb.start()
        try:
            while self._running:
                intent = self.claim_next_intent(identity)
                if not intent:
                    time.sleep(3)
                    continue

                print(f"[{identity}] claimed: {intent['text'][:60]}", flush=True)

                from suijin.server.swarm.worker_loop import execute_intent

                result = execute_intent(identity, intent)
                self.complete_intent(identity, intent["id"], result.get("state", "done"))
                print(f"[{identity}] {result.get('state', 'done')}: {intent['text'][:50]}", flush=True)
        finally:
            hb_stop.set()
            hb.join(timeout=2.0)

    def claim_next_intent(self, agent_id: str) -> dict | None:
        self._last_work_ts = time.time()
        """Give this agent the next open intent. Marks it running.

        Own swarm first (operator plan 2026-11-28): with two swarms live, Immutable's
        lanes must never be claimed by Acme's agent. Unswarmed intents (swarm '' /
        NULL) stay claimable by anyone — that is how work queued before a swarm
        existed still gets picked up."""
        with contextlib.suppress(sqlite3.Error):
            mine = self._db.execute("SELECT swarm, kind FROM agents WHERE id = ?", (agent_id,)).fetchone()
            swarm = str(mine[0] or "default") if mine else "default"
            kind = str(mine[1] or "engagement").lower() if mine else "engagement"
            # THE TWO WORLDS (operator 2026-11-29): a swarm agent claims ONLY its
            # own swarm's lanes — never unswarmed (engagement) work, never another
            # swarm's. Engagement and chat agents claim their own swarm first and
            # may fall back to unswarmed intents (the pre-swarm world's work).
            if kind == "swarm":
                row = self._db.execute(
                    "SELECT id, text, engagement, parent_fact FROM intents "
                    "WHERE state = 'open' AND swarm = ? "
                    "ORDER BY created_at LIMIT 1",
                    (swarm,),
                ).fetchone()
            else:
                row = self._db.execute(
                    "SELECT id, text, engagement, parent_fact FROM intents "
                    "WHERE state = 'open' AND (swarm = '' OR swarm IS NULL OR swarm = ?) "
                    "ORDER BY CASE WHEN swarm = ? THEN 0 ELSE 1 END, created_at LIMIT 1",
                    (swarm, swarm),
                ).fetchone()
            if not row:
                return None
            iid, text, engagement, parent_fact = row
            # CLAIM IS THE UPDATE, NOT THE SELECT (field 2026-12-06, review):
            # two agents racing the same row both SELECTed it, then both
            # executed it — the winner's complete_intent was later clobbered
            # by the loser's. The rowcount is the claim: only the UPDATE that
            # moved the row returns work.
            cur = self._db.execute(
                "UPDATE intents SET state = 'running', agent_id = ?, claimed_at = ? WHERE id = ? AND state = 'open'",
                (agent_id, time.time(), iid),
            )
            if cur.rowcount != 1:
                self._db.commit()
                return None
            self._db.execute("UPDATE agents SET current_intent = ? WHERE id = ?", (iid, agent_id))
            self._db.commit()
            return {"id": iid, "text": text, "engagement": engagement, "parent_fact": parent_fact}
        return None

    def complete_intent(self, agent_id: str, intent_id: str, state: str, note: str = ""):
        """Mark an intent done/exhausted/blocked."""
        if state not in ("done", "exhausted", "blocked"):
            state = "done"
        with contextlib.suppress(sqlite3.Error):
            self._db.execute(
                "UPDATE intents SET state = ?, completed_at = ? WHERE id = ? AND agent_id = ?",
                (state, time.time(), intent_id, agent_id),
            )
            self._db.execute("UPDATE agents SET current_intent = NULL WHERE id = ?", (agent_id,))
            self._db.commit()

    # ── health monitoring ────────────────────────────────────────

    def register_agent(self, agent_id: str, identity: str, swarm: str = "default", kind: str = ""):
        with contextlib.suppress(sqlite3.Error):
            # ON CONFLICT UPDATE (not REPLACE): a replace wipes columns a
            # pre-registration set (swarm, current_intent — structured mode
            # registers the hierarchy before the agents connect).
            # agents.kind (2026-11-29): swarm | engagement | chat — decides what
            # this agent may claim (see claim_next_intent). Column added lazily
            # for databases born before the two-worlds rule.
            with contextlib.suppress(sqlite3.Error):
                self._db.execute("ALTER TABLE agents ADD COLUMN kind TEXT DEFAULT ''")
            self._db.execute(
                "INSERT INTO agents (id, identity, joined_at, last_heartbeat, status, swarm, kind) "
                "VALUES (?, ?, ?, ?, 'active', ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET identity=excluded.identity, "
                "last_heartbeat=excluded.last_heartbeat, "
                "status=CASE WHEN agents.status = 'paused' THEN 'paused' ELSE 'active' END, "
                "swarm=COALESCE(NULLIF(excluded.swarm, ''), agents.swarm), "
                "kind=COALESCE(NULLIF(excluded.kind, ''), agents.kind)",
                (agent_id, identity, time.time(), time.time(), swarm, str(kind or "")),
            )
            self._db.commit()
        self._agents[agent_id] = {"identity": identity, "last_hb": time.time(), "intent": None}
        self._last_work_ts = time.time()

    _HB_COMMIT_S = 1.0  # batched commit cadence (≤1s lost on a crash; the
    # staleness windows are 15s health / 120s sweep / 300s row-drop)

    def heartbeat(self, agent_id: str):
        with contextlib.suppress(sqlite3.Error):
            self._db.execute("UPDATE agents SET last_heartbeat = ? WHERE id = ?", (time.time(), agent_id))
            # COMMIT BATCHING (2026-12-07, efficiency round): 100 agents ×
            # heartbeat = a commit storm on one writer. Batched to ≤1s —
            # claims/completes still commit immediately.
            now = time.monotonic()
            if now - getattr(self, "_hb_commit_at", 0.0) > self._HB_COMMIT_S:
                self._db.commit()
                self._hb_commit_at = now
        if agent_id in self._agents:
            self._agents[agent_id]["last_hb"] = time.time()

    def _health_loop(self):
        """Every 5s: check for dead agents, requeue their intents."""
        while self._running:
            time.sleep(5.0)
            now = time.time()
            for aid, info in list(self._agents.items()):
                if now - info["last_hb"] > self._heartbeat_timeout:
                    # dead agent — requeue its intent
                    with contextlib.suppress(sqlite3.Error):
                        self._db.execute(
                            "UPDATE intents SET state = 'open', agent_id = NULL WHERE agent_id = ? AND state = 'running'",
                            (aid,),
                        )
                        self._db.execute("UPDATE agents SET status = 'dead' WHERE id = ?", (aid,))
                        self._db.commit()
                    self.bus._route("/swarm/status", {"event": "agent_dead", "agent": aid})
                    self._agents.pop(aid, None)

            # db-level stale sweep — two classes the in-memory check misses:
            #  (a) intents still 'running' under an agent from a PREVIOUS
            #      coordinator run (killed with the old swarm; it never
            #      registered here, so no heartbeat ever times it out)
            #  (b) agent rows that stopped heartbeating (dead rows inflate
            #      the status count — 38 shown, 8 alive)
            # Own connection per cycle: self._db is shared with the bus
            # listener thread, and concurrent cursor use on one sqlite3
            # connection raises ProgrammingError — which the suppress
            # below would swallow, silently killing the whole sweep.
            try:
                import sqlite3 as _sq

                sweep_db = _sq.connect(str(swarm_db_path()), timeout=5)
                stale_after = 120.0  # seconds without a live claimant
                rows = sweep_db.execute(
                    "SELECT id, agent_id, claimed_at FROM intents WHERE state = 'running'"
                ).fetchall()
                requeued = 0
                for iid, aid, claimed in rows:
                    if aid in self._agents:
                        continue  # live agent — its intent, leave it
                    # BUG FIX 2026-11-06: this was `now - claimed > now - 120`
                    # — comparing an AGE to a TIMESTAMP, true only for claims
                    # from 1970. The sweep could never requeue anything;
                    # 5 orphaned intents sat 'running' under dead agents
                    # for 11 hours while this printed "requeued 0".
                    if claimed and (now - float(claimed)) > stale_after:
                        sweep_db.execute(
                            "UPDATE intents SET state = 'open', agent_id = NULL, claimed_at = NULL WHERE id = ?",
                            (iid,),
                        )
                        requeued += 1
                # NOTE: (now - 300.0,) — the trailing comma makes it a
                # 1-tuple; without it sqlite3 sees a bare float and every
                # sweep dies at this line, silently (suppressed), and the
                # requeue UPDATEs above roll back with the missing commit
                cur = sweep_db.execute("DELETE FROM agents WHERE last_heartbeat < ?", (now - 300.0,))
                # blocked AND exhausted intents get ONE automatic retry —
                # exhausted means the worker hit the turn cap mid-hunt
                # (real work done, lane not finished); a fresh conversation
                # continues it from the notes. Poison intents stop at 2
                # attempts. Column added lazily: the schema predates this.
                with contextlib.suppress(_sq.Error):
                    sweep_db.execute("ALTER TABLE intents ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
                retry = sweep_db.execute(
                    "UPDATE intents SET state = 'open', agent_id = NULL, claimed_at = NULL, "
                    "attempts = attempts + 1 WHERE state IN ('blocked', 'exhausted') "
                    "AND attempts < 1 AND completed_at < ?",
                    (now - 600,),
                )
                sweep_db.commit()
                sweep_db.close()
                self._autopilot_check(now)
                self._swarm_done_check(now)
                # THE REFEREE (LEADER-HUNT-CLOCK-PLAN): expire running swarms at
                # zero time or over their spend cap, with a chain record.
                with contextlib.suppress(Exception):
                    from suijin.server.swarm import hunt_clock

                    hunt_clock.referee(now)
                # THE BOX IDLE LIFECYCLE (operator 2026-12-16): a box unused for the
                # idle period sleeps; the next action wakes it. One policy function
                # (box_idle.idle_decision) decides, this only ticks it.
                with contextlib.suppress(Exception):
                    from suijin.server.box import box_idle

                    box_idle.sleep_idle_boxes(now)
                # LEDGER ON THE BUS — REMOVED (field 2026-12-06, review): this
                # block was dead twice over. The `rows = ... if False else []`
                # assignment computed nothing, and the publish below called
                # `self._client` — an attribute of _MeshBridge, never of the
                # coordinator — so every cycle raised AttributeError into the
                # suppress. It also hardcoded the `_default` engagement. The
                # ledger still reaches every node through the mesh bridge; a
                # per-engagement bus broadcast belongs to the remote-join work.
                if requeued or cur.rowcount or (retry.rowcount if retry else 0):
                    print(
                        f"[health] sweep: requeued {requeued} orphaned intent(s), "
                        f"dropped {cur.rowcount} dead agent row(s), "
                        f"retried {retry.rowcount if retry else 0} blocked intent(s)",
                        flush=True,
                    )
            except Exception as sweep_exc:  # TEMP: expose the silent killer
                import traceback

                traceback.print_exc()
                print(f"[health] sweep failed: {sweep_exc!r}", flush=True)

    def _autopilot_check(self, now: float) -> None:
        """IDLE AUTOPILOT — the 2026-11-05 overnight lesson: eight agents
        sat idle for 8 HOURS on an empty queue while facts existed. When
        nothing is open/running, all agents idle >10 min, and facts
        exist, queue deepening intents from the latest facts. Hourly
        cap + duplicate-summary guard: it can never runaway-loop."""
        with contextlib.suppress(Exception):
            from suijin.modules.platform.lib.config_loader import load_config

            if str((load_config() or {}).get("swarm_autopilot", "true")).lower() in ("false", "0", "no", "off"):
                return  # operator switched it off in settings
        with contextlib.suppress(Exception):
            if not self._agents or now - self._autopilot_last <= 3600:
                return
            # PER SWARM (operator plan 2026-11-28): one open intent in some other swarm
            # used to freeze the autopilot everywhere — the thing that silently stalled
            # overnight runs. Each swarm's own queue is judged on its own.
            added = 0
            idles = self._db.execute(
                "SELECT DISTINCT swarm FROM agents WHERE status = 'active' AND current_intent IS NULL "
                "AND last_heartbeat > ?",
                (now - 30,),
            ).fetchall()
            for (swarm,) in idles:
                busy = self._db.execute(
                    "SELECT COUNT(*) FROM intents WHERE state IN ('open', 'running') AND swarm = ?",
                    (str(swarm or "default"),),
                ).fetchone()[0]
                if busy:
                    continue
                for (summary,) in self._db.execute(
                    "SELECT summary FROM facts WHERE engagement = ? OR engagement = '' OR engagement IS NULL "
                    "ORDER BY created_at DESC LIMIT 3",
                    (str(swarm or ""),),
                ).fetchall():
                    text = f"continue investigation: {str(summary)[:180]}"
                    dup = self._db.execute(
                        "SELECT COUNT(*) FROM intents WHERE text LIKE ?", (f"%{str(summary)[:60]}%",)
                    ).fetchone()[0]
                    if dup:
                        continue
                    self._db.execute(
                        "INSERT INTO intents (id, text, state, engagement, created_at, swarm) "
                        "VALUES (?, ?, 'open', ?, ?, ?)",
                        (f"in_{os.urandom(6).hex()}", text, str(swarm or ""), now, str(swarm or "default")),
                    )
                    added += 1
            self._db.commit()
            if added:
                self._last_work_ts = now
                print(f"[autopilot] idle swarm(s) → queued {added} follow-up intent(s) from facts", flush=True)
            self._autopilot_last = now

    def _swarm_done_check(self, now: float) -> None:
        """An end state (operator plan S5): a running swarm with no open or running work
        and no live agent is DONE in its definition — the journal shows it, the page
        shows it, nothing waits on it. Checked at most once a minute."""
        if now - self._done_last < 60:
            return
        self._done_last = now
        with contextlib.suppress(Exception):
            from suijin.server.swarm import registry

            for row in registry.list_swarms(include_legacy=False):
                if row.get("status") != "running":
                    continue
                sid = str(row.get("id") or "")
                if not sid:
                    continue
                busy = self._db.execute(
                    "SELECT COUNT(*) FROM intents WHERE state IN ('open', 'running') AND swarm = ?", (sid,)
                ).fetchone()[0]
                if busy:
                    continue
                live = self._db.execute(
                    "SELECT COUNT(*) FROM agents WHERE swarm = ? AND status = 'active' AND last_heartbeat > ?",
                    (sid, now - 30),
                ).fetchone()[0]
                if live:
                    continue
                # A PAUSED SWARM IS NOT DONE (field 2026-12-07): paused agents hold with
                # status='paused', so the live count is 0 — the old check read that as
                # "done" and the page lied. Paused agents hold the swarm at paused;
                # done means nothing alive at all.
                paused = self._db.execute(
                    "SELECT COUNT(*) FROM agents WHERE swarm = ? AND status = 'paused'",
                    (sid,),
                ).fetchone()[0]
                if paused:
                    registry.set_status(sid, "paused")
                    print(f"[registry] swarm {sid} has paused agents → paused (not done)", flush=True)
                    continue
                registry.set_status(sid, "done")
                print(f"[registry] swarm {sid} has no work and no live agents → done", flush=True)

    # ── rate limiting (per-target, across ALL agents) ───────────

    def check_rate(self, host: str) -> float:
        """Shared token bucket. Returns seconds to wait (0 = go)."""
        max_per_sec = 10.0  # default; configurable per host
        now = time.time()
        with contextlib.suppress(sqlite3.Error):
            row = self._db.execute("SELECT tokens, last_refill FROM rate_limits WHERE host = ?", (host,)).fetchone()
            if row is None:
                self._db.execute(
                    "INSERT OR IGNORE INTO rate_limits (host, tokens, last_refill, max_per_sec) VALUES (?, ?, ?, ?)",
                    (host, max_per_sec, now, max_per_sec),
                )
                self._db.commit()
                return 0.0
            tokens, last_refill = row
            elapsed = now - last_refill
            tokens = min(max_per_sec, tokens + elapsed * max_per_sec)
            if tokens >= 1.0:
                self._db.execute(
                    "UPDATE rate_limits SET tokens = tokens - 1.0, last_refill = ? WHERE host = ?",
                    (now, host),
                )
                self._db.commit()
                return 0.0
            self._db.execute("UPDATE rate_limits SET tokens = ?, last_refill = ? WHERE host = ?", (tokens, now, host))
            self._db.commit()
            return (1.0 - tokens) / max_per_sec
        return 0.0

    # ── status ───────────────────────────────────────────────────

    def status(self) -> dict:
        with contextlib.suppress(sqlite3.Error):
            agents = self._db.execute("SELECT COUNT(*) FROM agents WHERE status = 'active'").fetchone()[0]
            open_i = self._db.execute("SELECT COUNT(*) FROM intents WHERE state = 'open'").fetchone()[0]
            running_i = self._db.execute("SELECT COUNT(*) FROM intents WHERE state = 'running'").fetchone()[0]
            done_i = self._db.execute("SELECT COUNT(*) FROM intents WHERE state = 'done'").fetchone()[0]
            confirmed = self._db.execute("SELECT COUNT(*) FROM findings WHERE status = 'confirmed'").fetchone()[0]
            facts = self._db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            return {
                "agents": agents,
                "intents_open": open_i,
                "intents_running": running_i,
                "intents_done": done_i,
                "findings_confirmed": confirmed,
                "facts": facts,
                "bus_port": self.bus.port,
                "bus_stats": self.bus.stats,
            }
        return {"agents": 0, "bus_port": self.bus.port, "bus_stats": self.bus.stats}


class _MeshBridge:
    """gc.log <-> /mesh/chat. A BRIDGED line is tagged '[bus]' in the
    file and skipped when read back; bus publishes from the bridge carry
    _bridge=True so the bus side never echoes twice."""

    def __init__(self, coord):
        self._coord = coord
        self._client = None
        self._running = True
        self._seen_bytes = 0

    def _gc_log(self):
        from suijin.server.agent.lib.mesh import _gc_log

        return _gc_log()

    def _connect(self):
        if self._client is not None and self._client.connected:
            return True
        from suijin.server.mesh.bus import BusClient

        with contextlib.suppress(Exception):
            self._client = BusClient()
            if self._client.connect("127.0.0.1", self._coord.bus.port, "mesh-bridge"):
                self._client.subscribe("/mesh/**")
                return True
            self._client = None
        return False

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="mesh-bridge").start()

    def _run(self):
        import time as _t

        _spammed = {"n": 0}
        while self._running:
            try:
                if not self._connect():
                    _t.sleep(2)
                    continue
                # 1. file -> bus: new gc.log lines
                p = self._gc_log()
                if p.exists():
                    size = p.stat().st_size
                    if self._seen_bytes == 0:
                        # FIRST CYCLE: baseline at the current size — never
                        # replay gc.log history onto the bus (the first proof
                        # flooded subscribers with 85KB of old lines and the
                        # assertion drained only the first 30)
                        self._seen_bytes = size
                    elif size > self._seen_bytes:
                        with p.open("r", encoding="utf-8", errors="replace") as f:
                            if self._seen_bytes:
                                f.seek(self._seen_bytes)
                            for ln in f:
                                ln = ln.strip()
                                if ln and "[bus]" not in ln:
                                    parts = ln.split("|", 4)
                                    msg = parts[-1] if parts else ln
                                    self._client.publish(
                                        "/mesh/chat", {"line": ln[:400], "src": "file", "msg": str(msg)[:300]}
                                    )
                        self._seen_bytes = size
                    elif size < self._seen_bytes:
                        self._seen_bytes = 0  # truncated/rotated
                # 2. bus -> file: peer publishes land in gc.log tagged
                for m in self._client.drain(40):
                    with contextlib.suppress(Exception):
                        pl = m.get("payload") or {}
                        if pl.get("_bridge") or pl.get("src") == "file":
                            continue
                        msg = str(pl.get("msg") or pl.get("line") or "").strip()
                        if not msg:
                            continue
                        from suijin.server.agent.lib.mesh import mesh_dir

                        mesh_dir().mkdir(parents=True, exist_ok=True)
                        with self._gc_log().open("a", encoding="utf-8") as f:
                            stamp = time.strftime("%H:%M:%S")
                            f.write(f"{stamp}|bridge|mesh-bridge[bus]|{pl.get('engagement', '')}|{msg[:380]}\n")
                        self._seen_bytes = self._gc_log().stat().st_size
            except Exception as e:  # noqa: BLE001 — log once, keep bridging
                if _spammed["n"] < 3:
                    _spammed["n"] += 1
                    print(f"[mesh-bridge] cycle error: {e.__class__.__name__}: {str(e)[:120]}", flush=True)
            _t.sleep(1)

    def stop(self):
        self._running = False
        with contextlib.suppress(Exception):
            if self._client:
                self._client.close()


class _BusEventListener:
    """Listens on the bus for /swarm/status messages and keeps the
    coordinator's database in sync. This is what makes `suijin swarm
    status` show real agents."""

    def __init__(self, coordinator: "SwarmCoordinator"):
        self._coord = coordinator
        self._client = None
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self):
        from suijin.server.mesh.bus import BusClient

        self._client = BusClient()
        if self._client.connect("127.0.0.1", self._coord.bus.port, "coordinator-listener"):
            self._client.subscribe("/swarm/**")
            # operator commands from the web console (/cmd/stop …): mark
            # agents stopped in the db — inline agents check the flag at
            # each turn boundary (process agents get /cmd/** directly)
            self._client.subscribe("/cmd/**")
            # the DATA LAYER answers here (suijin.server.data) — boxes and
            # remote clients query over the bus; without this subscription
            # /data/query requests reached the broker but never the handler
            # (field test from inside a container, 2026-11-06)
            self._client.subscribe("/data/**")
            self._running = True
            self._thread = threading.Thread(target=self._listen_loop, daemon=True, name="bus-listener")
            self._thread.start()

    def stop(self):
        self._running = False
        if self._client:
            self._client.close()

    def _listen_loop(self):
        """Drain bus messages and sync the database."""
        while self._running:
            msgs = self._client.drain(50) if self._client else []
            for msg in msgs:
                # one bad handler must NEVER kill the listener — the whole
                # swarm board (registrations, heartbeats) dies with it
                with contextlib.suppress(Exception):
                    self._handle(msg)
            time.sleep(0.2)

    def _handle(self, msg: dict):
        topic = str(msg.get("topic") or "")
        payload = msg.get("payload") or {}
        event = str(payload.get("event") or "")

        if "/cmd/" in topic:
            cmd = topic.rsplit("/", 1)[-1].lower()
            if cmd in ("stop", "graceful_stop", "shutdown"):
                with contextlib.suppress(sqlite3.Error):
                    swarm = str((payload or {}).get("swarm") or "")
                    if swarm:
                        self._coord._db.execute(
                            "UPDATE agents SET status = 'stopped' WHERE swarm = ? AND status != 'dead'", (swarm,)
                        )
                    else:
                        self._coord._db.execute("UPDATE agents SET status = 'stopped' WHERE status != 'dead'")
                    self._coord._db.commit()
            # THE CLOCK FOLLOWS PAUSE/RESUME (LEADER-HUNT-CLOCK-PLAN): paused time
            # never counts against the hunt, resumed time does.
            if cmd in ("pause", "resume"):
                with contextlib.suppress(Exception):
                    from suijin.server.swarm import hunt_clock, registry

                    swarm_id = str((payload or {}).get("swarm") or "")
                    definition = registry.load(swarm_id) if swarm_id else None
                    if definition and definition.get("clock"):
                        if cmd == "pause":
                            hunt_clock.paused(definition["clock"], now=time.time())
                        else:
                            hunt_clock.resumed(definition["clock"], now=time.time())
                        registry.save(definition)
            # /cmd/steer lands in gc.log via the web adapter; nothing here
        if "/swarm/status" in topic:
            if event == "agent_joined":
                agent_id = str(payload.get("agent") or "")
                identity = agent_id
                self._coord.register_agent(
                    agent_id, identity, swarm=str(payload.get("swarm") or ""),
                    kind=str(payload.get("kind") or ""))
            elif event == "heartbeat":
                agent_id = str(payload.get("agent") or "")
                self._coord.heartbeat(agent_id)
            elif event == "agent_dead":
                pass  # handled by the health loop
            elif event == "spawn_agents":
                # SPAWN IN-PROCESS AGENTS: N work loops as asyncio tasks in
                # this coordinator — one interpreter, full tool access,
                # ~10MB per agent instead of ~250MB
                count = int(payload.get("count") or 0)
                swarm = str(payload.get("swarm") or "default")
                identities = payload.get("identities") or []
                for identity in identities[:count]:
                    import threading

                    t = threading.Thread(
                        target=self._coord._run_inline_agent,
                        args=(identity, swarm),
                        daemon=True,
                        name=f"agent-{identity}",
                    )
                    t.start()
                    self._coord.register_agent(
                        identity, identity, swarm=swarm,
                        kind=str(payload.get("agent_kind") or "engagement"))

        elif "/data/query" in topic:
            # THE DATA LAYER over the bus: one aggregator (suijin.server
            # .data), same answers for local screens AND remote clients
            # (boxes via host.docker.internal, future desktop/web UIs).
            rid = str(payload.get("_rid") or "")
            reply_to = str(payload.get("_reply_to") or "")
            if rid and reply_to:
                import threading as _th

                from suijin.server.data import query as _data_query

                q = str(payload.get("q") or "all")
                eng = str(payload.get("engagement") or "_default")

                def _answer():
                    with contextlib.suppress(Exception):
                        result = _data_query(q, engagement=eng)
                        self._client.publish(reply_to, {"_rid": rid, "_result": result})

                _th.Thread(target=_answer, daemon=True).start()  # async: never block the listener

        elif "/work" in topic:
            # an agent completed an intent — update the database
            intent_id = str(payload.get("intent") or "")
            agent_id = str(payload.get("agent") or "")
            state = str(payload.get("state") or "")
            if intent_id and agent_id:
                self._coord.complete_intent(agent_id, intent_id, state)

        elif "/findings" in topic:
            # a finding landed — store it
            agent_id = str(payload.get("agent") or payload.get("from") or "")
            finding_text = str(payload.get("finding") or payload.get("msg") or "")
            if finding_text:
                import hashlib

                fid = "fi_" + hashlib.sha1(finding_text.encode()).hexdigest()[:12]
                with contextlib.suppress(sqlite3.Error):
                    self._coord._db.execute(
                        "INSERT OR REPLACE INTO findings (id, title, status, agent_id, created_at) VALUES (?, ?, 'confirmed', ?, ?)",
                        (fid, finding_text[:300], agent_id, time.time()),
                    )
                    self._coord._db.commit()

        elif "/facts" in topic:
            # a fact was recorded — store it
            agent_id = str(payload.get("agent") or payload.get("from") or "")
            summary = str(payload.get("summary") or "")
            evidence = str(payload.get("evidence") or "")
            if summary:
                import hashlib

                fact_id = "fa_" + hashlib.sha1(summary.encode()).hexdigest()[:12]
                with contextlib.suppress(sqlite3.Error):
                    self._coord._db.execute(
                        "INSERT OR IGNORE INTO facts (id, summary, evidence, agent_id, created_at) VALUES (?, ?, ?, ?, ?)",
                        (fact_id, summary[:500], evidence[:300], agent_id, time.time()),
                    )
                    self._coord._db.commit()


# ── the CLI entry point ───────────────────────────────────────────────


def _sweep_orphans() -> None:
    """Kill processes orphaned by a dead coordinator: browser shells with
    no living parent, and agent processes from the tracked pid file
    (structured._track_hunt_pid and the console both write
    swarm/console-agents.pids — one file, swept once)."""
    import subprocess as _sp

    killed = 0
    # 1. browser shells whose parent is init (PPID <= 1)
    try:
        out = _sp.run(["pgrep", "-f", "chrome-headless-shell|chromium"], capture_output=True, text=True, timeout=5)
        for pid_s in out.stdout.split():
            with contextlib.suppress(ValueError):
                pid = int(pid_s)
                ppid_out = _sp.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=3)
                if int(ppid_out.stdout.strip() or 0) <= 1:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        os.kill(pid, 9)
                        killed += 1
    except Exception:  # noqa: BLE001 - a sweep failure leaves the strays; say so in the log
        import logging

        logging.getLogger("suijin").debug("orphan browser sweep failed", exc_info=True)
    # 2. tracked agent pids — the coordinator is (re)starting, any agent
    # from a previous run is a stray
    with contextlib.suppress(Exception):
        from suijin.server.swarm.coordinator import swarm_db_path

        pids_file = swarm_db_path().parent / "console-agents.pids"
        if pids_file.is_file():
            for pid_s in pids_file.read_text().split():
                with contextlib.suppress(ValueError, ProcessLookupError, OSError):
                    os.kill(int(pid_s), 9)
                    killed += 1
            with contextlib.suppress(OSError):
                pids_file.unlink()
    if killed:
        print(f"[sweep] killed {killed} orphaned process(es) from the previous run")


def run_swarm_start(args=None) -> int:
    """`suijin swarm start` — start the coordinator in the foreground."""
    from rich.console import Console

    # NO ORPHANS SWEEP (operator ruling 2026-11-17): a coordinator restart
    # inherits whatever its dead predecessor left behind — PPID-1 chrome
    # shells, agents still registered as active. Kill them before boot so
    # the swarm starts from a clean process table.
    _sweep_orphans()

    from suijin.server.platform.lib.memory_guard import start_guard as _memory_guard

    _memory_guard("coordinator")
    console = Console()
    coord = SwarmCoordinator()
    coord.start()

    console.print("[green]swarm coordinator started[/green]")
    console.print(f"  bus: tcp://127.0.0.1:{coord.port}")
    console.print(f"  database: {swarm_db_path()}")
    console.print(f"\n  agents connect with: suijin agent --coordinator 127.0.0.1:{coord.port}")
    console.print("  status: [cyan]suijin swarm status[/cyan] (from another terminal)")
    console.print("\n  [dim]press Ctrl+C to stop[/dim]")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]stopping…[/yellow]")
        coord.stop()
        console.print("[green]stopped[/green]")
        return 0


def run_swarm_status(args=None) -> int:
    """`suijin swarm status` — one-line snapshot."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    # check if the bus is running
    from suijin.server.mesh.bus import discover_bus

    bus_addr = discover_bus()
    if not bus_addr:
        console.print("[yellow]no swarm coordinator running[/yellow]")
        console.print("  start one: [cyan]suijin swarm start[/cyan]")
        return 1

    # connect and read status
    client = BusClient()
    if not client.connect(bus_addr[0], bus_addr[1], "status-probe"):
        console.print("[red]coordinator unreachable[/red]")
        return 1

    # TODO: when the coordinator handles a STATUS op, query it
    # For now read the database directly
    db = sqlite3.connect(str(swarm_db_path()), timeout=5)

    table = Table(title="swarm status", show_header=True)
    table.add_column("metric", style="cyan")
    table.add_column("value", style="bold")

    with contextlib.suppress(sqlite3.Error):
        for label, q in [
            ("agents", "SELECT COUNT(*) FROM agents WHERE status = 'active'"),
            ("intents open", "SELECT COUNT(*) FROM intents WHERE state = 'open'"),
            ("intents running", "SELECT COUNT(*) FROM intents WHERE state = 'running'"),
            ("findings confirmed", "SELECT COUNT(*) FROM findings WHERE status = 'confirmed'"),
            ("facts", "SELECT COUNT(*) FROM facts"),
        ]:
            val = db.execute(q).fetchone()[0]
            table.add_row(label, str(val))

    console.print(table)

    # THE HONEST BOARD — every finding with its true status. reported
    # (unverified) / verified / confirmed / duplicate / false_positive
    # all show; nothing is hidden behind an aggregate count.
    with contextlib.suppress(sqlite3.Error):
        rows = db.execute("SELECT severity, status, title FROM findings ORDER BY created_at DESC LIMIT 10").fetchall()
        if rows:
            board = Table(title="findings — the honest board", show_header=True)
            board.add_column("severity", style="bold")
            board.add_column("status", style="dim")
            board.add_column("title")
            style = {"critical": "red", "high": "red", "medium": "yellow", "low": "cyan", "info": "dim"}
            for sev, st, title in rows:
                board.add_row(sev, st, (title or "")[:70], style=style.get(str(sev).lower(), ""))
            console.print(board)
            extra = db.execute("SELECT COUNT(*) FROM findings").fetchone()[0] - len(rows)
            if extra > 0:
                console.print(f"[dim]…and {extra} older finding(s)[/dim]")

    db.close()
    client.close()
    return 0
