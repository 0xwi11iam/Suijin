# context.md — repo facts for every agent working here

AGENTS.md mandates this file stays current. Bootstrapped 2026-12-07.
Update it when repo facts change: test counts, new modules, architecture
shifts. One screen, facts only — decisions live in `agent-vault/decisions.md`,
the running work log in `agent-vault/sessions.md`, fixes in
`agent-vault/bugs-ledger.md`.

## What Suijin is

A modular autonomous red-teaming platform: a single-operator TUI + CLI
that drives one agent through one engagement (recon → exploit → verify →
report), with a tool dispatch layer, provider routing to LLMs, confined
agent subprocesses, and per-engagement state under `~/.suijin/`. Python
codebase in `suijin/`.

## 2026-12-26 archive ruling

The swarm subsystem (`suijin/server/swarm`, `suijin/server/mesh`), the
browser frontend (`server/web`, `suijin/server/web`), the swarm/mesh
tests and browser journeys, `scripts/bootstrap-agent.sh`, and
`assets/dashboard_demo.png` were moved into the local-only gitignored
`archive/` folder. They are not part of the shipped repository.
The CLI verbs `swarm`, `agent`, `web`, and `operator` were removed.
`README.md` was rewritten from scratch around the remaining product:
Red Team TUI, CLI, evidence/reporting, the Box, module SDK.

## Ground truth

- TUI selector: "Select Mode" with EXACTLY two modes — Red Team / Settings
  (+ Exit). The advanced/basic `operator_mode` spine, the Operator Tools
  menu, and the Swarm Control selector row are RETIRED.
  `suijin/modules/console/lib/operator_tui.py` is deleted; CLI verbs that
  remain are untouched. Red Team's Load Objective menu has
  "Resume a saved engagement (.sje)" (`run_load_cmd`).
- Confinement: `suijin/server/confinement.py` picks the process jail PER
  HOST — macOS `sandbox-exec`, Linux Landlock via
  `suijin/server/confinement_landlock.py` (stdlib ctypes helper:
  unprivileged, container-safe, FAILS CLOSED exit 126 with the reason);
  `jail_backend()` names what runs and `confinement_status` reports it.
  Every agent-controlled spawn is jailed: `result.run_command(..., jail=True)`
  is the ONE runner (opts in; infra keeps raw subprocess).
- Tool availability: `suijin/server/tools/lib/capability.py` is the ONE
  source of truth (`available_tools(ToolContext)` = installed check ∧
  grants ∧ policy ∧ platform ∧ mode ∧ phase). Every pack manifest declares a
  per-tool `availability: {check, why}`. Consumers: prompt catalog,
  executor (`dispatch.route_capabilities` / `available_route_tools`), and
  `tool_inventory`. `capability.reset_probes()` is the seam.
- Compaction: `suijin/server/agent/lib/compact.py` is the ONE engine
  (`plan_for` → `compact` → `apply_compaction`). Fixed 128k-char budget,
  last 5 messages verbatim, AI summary capped by max_tokens with a
  deterministic digest fallback, pins verbatim above the summary.
- Everything since 2026-12-06 was uncommitted on `main`; the working tree
  is the truth, not git history.
- THE SUIJIN PROTOCOL: `suijin/server/ops/lib/run_control.py` is the
  switchboard — five verbs (pause/resume/say/ask/answer), three derived
  states, two message kinds (user.message / assistant.message). TUI verbs
  and wire signals land there. Verb results are dicts
  `{ok, error?, delivery}`; wire-sourced verbs never republish. The roster
  module was archived, so roster status flips degrade to optional/no-op.
- GitHub push (operator order 2026-12-19): shipped = ON GITHUB; push main to
  origin in the same round. From this machine the network to GitHub is
  degraded — retry patiently with `-c http.version=HTTP/1.1`; SSH (port 22)
  is blocked.
- Backend suite: `pytest suijin/tests` (repo venv `.venv/bin/python`).
  Tests for archived surfaces moved to `archive/tests`. Last full counts:
  see `agent-vault/sessions.md` latest entry — the number moves every round.
- Gates: `scripts/check.sh` runs pytest + no-hardcode tripwire + ruff on
  changed files (no frontend checks).

## Architecture map (the short version)

- `suijin/server/agent/lib/` — supervisor, nodes/think_node.py (prompt +
  decision node), compact.py, mesh.py (filesystem cross-session mesh for
  local terminal windows; ephemeral, untrusted-wrapped).
- `suijin/server/tools/lib/` — dispatch, http_replay (governed + raw,
  scope-gated), transport_guards (scope/rate/identity rails), findings,
  auth_session, dead_regions, exploit_catalog.
- `suijin/server/browser_service.py` — the ONE owner of Playwright
  launches: `launch()` headless by default, `jar_context(target)`,
  `persistent_context`, and capture (`start_capture`/`stop_capture` →
  `~/.suijin/browser/sessions/<target>.json`). CLI:
  `suijin capture start|stop <target>`.
- `suijin/server/providers/lib/__init__.py` — provider transports;
  `zai:`-prefixed models route by prefix; retry cadence helpers
  (`is_retryable_transport_error`, `operator_retry_delay`) shared by
  worker_loop and chat_operator.
- `suijin/server/confinement.py` — the ONE confinement opinion:
  `jail_path` (tool-layer write targets, resolve-checked;
  `local_access=true` passes real paths outside the system floor),
  `executor_env` (HOME/TMPDIR always inside the agent's engagement folder),
  `wrap_exec` (OS jail when sandbox-exec exists and `executor_sandbox` is
  on) and `confinement_status`.
- `suijin/server/platform/lib/workspace.py` `LAYOUT` is the documented
  `~/.suijin` layout (one owner per folder).
- `suijin/server/box/` — box/sandbox engine helpers (hypervisor,
  box_registry, box_status). Container Docker calls are pinned to the live
  daemon (`engine.docker_cli` / `engine.docker_host_pin`).
- `suijin/server/api/server.py` — explicit keyed read-only API; `suijin
  api start` only, never auto-started. `suijin/modules/console/lib/gateway.py`
  serves the desktop-app gateway.
- Dual namespace: `suijin.modules.*` imports alias `suijin.server.*` via
  the meta-path unifier (`platform/lib/namespace_unifier.py`) — one
  module object per file; do not add new `suijin.modules` imports.
- `archive/` — local-only, gitignored; never referenced by shipped code.

## Standing rules that shape the code

- `LOCAL-AGENT-RULES.md` (gitignored) — the anti-debt rules.
- Fix the class, not the instance. No silent swallows on state-changing
  code. Bounded-by-default caches.
- Agent runtime data lives ONLY in `~/.suijin/`; engagement names never
  enter committed artifacts (`tests/ops/test_no_hardcode.py` enforces).

## Known debt (owned, ledgered — see bugs-ledger round 4 + agent-board)

- think_node decision core split, redteamer run-function split, providers
  retry consolidation.
- Liveness threshold drift (30s vs 90s) — two constants to unify.
- `suijin.modules.*` shim retirement (many call sites) — cosmetic, unifier
  already dedupes.
- Some archived-subsystem lazy imports remain wrapped as best-effort no-ops
  (findings board writes, dead-region bus publish, parity roster/db rows);
  safe on solo runs, should be removed in a follow-up pass.
