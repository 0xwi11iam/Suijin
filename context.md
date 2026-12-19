# context.md — repo facts for every agent working here

AGENTS.md mandates this file stays current. Bootstrapped 2026-12-07
(it did not exist despite the ruling — flagged since 2026-12-05).
Update it when repo facts change: test counts, new modules, architecture
shifts. One screen, facts only — decisions live in `agent-vault/decisions.md`,
the running work log in `agent-vault/sessions.md`, fixes in
`agent-vault/bugs-ledger.md`.

## What Suijin is

A multi-agent bug-bounty orchestrator: one operator console (web :8790 +
curses TUI), a swarm coordinator (bus + sqlite swarm.db), host agents and
Docker-boxed agents, a tool dispatch layer, provider routing to LLMs, and
per-engagement journals under `~/.suijin/`. Python backend in `suijin/`
(~82k lines), TypeScript console in `server/web/console-ui/`.

## Ground truth (update after every round that changes it)

- TUI (2026-12-19): the selector is "Select Mode" with EXACTLY two modes —
  Red Team / Settings (+ Exit). The advanced-basic `operator_mode` spine,
  the Operator Tools menu, and the Swarm Control selector row are RETIRED;
  `suijin/modules/console/lib/operator_tui.py` is DELETED (callers repointed
  to the swarm console; CLI verbs untouched). Red Team's Load Objective
  menu has "Resume a saved engagement (.sje)" (run_load_cmd).
- Engagement parity (2026-12-19): `suijin/server/ops/lib/engagement_parity.py`
  is the ONE parity path — a TUI red-team boot writes engagement.json,
  registers an agent row in swarm.db (same table/id convention as spawn,
  kind='engagement'), heartbeats via the runtime publisher, marks stopped on
  teardown, and rebuilds the engagement index. The web listing
  (data_stores._engagement_rows + ops /engagements) shows TUI engagements
  like GUI ones. Pinned: tests/ops/test_engagement_parity.py,
  tests/tools/test_mesh_parity_pin.py (mesh access is a PERMANENT rule),
  tests/console/test_mode_selector_menu.py.

- Backend suite: `pytest suijin/tests` (repo venv `.venv/bin/python`).
  Last full counts: see `agent-vault/sessions.md` latest entry — the
  number moves every round; do not trust this line, trust the last run.
- Frontend: `vitest` (316 as of 2026-12-19) + `tsc --noEmit` (0 errors).
- Confinement (2026-12-19): `suijin/server/confinement.py` picks the process
  jail PER HOST — macOS `sandbox-exec`, Linux Landlock via
  `suijin/server/confinement_landlock.py` (stdlib ctypes helper: unprivileged,
  container-safe, FAILS CLOSED exit 126 with the reason); `jail_backend()`
  names what runs and `confinement_status` reports it. The system floor is
  per platform (`_SYSTEM_FLOOR_DARWIN/_LINUX`). Every AGENT-controlled spawn
  is jailed: `result.run_command(..., jail=True)` is the ONE runner (opts in;
  infra keeps raw subprocess), and the agent-controlled sites use it
  (code_harness, metasploit, ssh_exec/pull/push, ensure_tools; terminal +
  shell_session keep their direct wrap_exec). CommandResult carries `.jailed`.
- Web serving (2026-12-19): `web/server.py` sets `Cache-Control: no-cache`
  on EVERY response (one middleware) — the UI builds to stable filenames, so
  without it a rebuild never reached the operator's browser.
- GitHub push (operator order 2026-12-19): shipped = ON GITHUB; push main to
  origin in the same round as the batch (the operator authorised it). From
  this machine the network to GitHub is degraded — retry patiently with
  `-c http.version=HTTP/1.1`; SSH (port 22) is blocked.
- Chat composers (hero + printer) share `model-effort-picker.tsx`; a chat's model/effort
  pick stores `runtime_pick` on the session meta and `_chat_generate` overlays it onto the
  routed config (effort rides `intelligence`). Thinking duration = the journal's real
  started/ended stamps or NO number (never invented); `thinking-duration.ts` is the pure half.
- Composer attachments: ONE model (`console-ui/src/console/composer-attachment-model.ts`)
  — the chat composer and the hero both render it; chat accepts images + text/code (they
  ride the message to `validate_attachments`), engagements accept text only (inbox upload).
- Tool availability (thread D, 2026-12-15): `suijin/server/tools/lib/capability.py`
  is the ONE source of truth (`available_tools(ToolContext)` = installed check ∧
  grants ∧ policy ∧ platform ∧ mode ∧ phase). Every pack manifest declares a
  per-tool `availability: {check, why}` (binary packs: `command -v X` or a python
  import; pure-python packs: `true` + the explicit why). Consumers: the prompt
  catalog (`prompts/tool_registry.build_tool_catalog_prompt`), the executor
  (`dispatch.route_capabilities` / `available_route_tools` + the `route_tool`
  refusal) and `tool_inventory`. Probe results memoize per (scope, tool, command),
  the set per context key; `capability.reset_probes()` is the seam.
- Compaction (thread E, 2026-12-15): `suijin/server/agent/lib/compact.py` is the ONE engine
  (`plan_for` → `compact` → `apply_compaction`). A FIXED 128k-char budget
  (`compaction_trigger_chars`), the last 5 messages verbatim (`compaction_keep_recent`),
  an AI-written summary capped by the request's own max_tokens
  (`compaction_summary_max_tokens`), the deterministic digest as the honest fallback
  (the journal record names which path ran), pins verbatim above the summary, and a
  model-switch trigger when history no longer fits the NEW model's window. Call sites:
  `think_node.py` (the only place a model switch happens), `worker_loop.py`, and
  `/compact` in `run_commands.py`.
- Everything since 2026-12-06 is UNCOMMITTED on `main` — the working
  tree is the truth, not git history.
- Web console runs on :8790 (`suijin web`); server stdout/stderr land in
  `/private/tmp/suijin-web-restart.log`.

## Architecture map (the short version)

- `suijin/server/web/` — FastAPI: `server.py` (app + guards + /ws),
  `console_api.py` (chat/engagement monolith — split is queued),
  `ops_api.py` + `data_stores.py` + `data_hub.py` (ops/data APIs; shared
  helpers live in `ops_common.py`), `mesh_api.py` (mesh chats: rail,
  threads, operator inject; routes declared on the ops router),
  `box_status.py`.
- `suijin/server/swarm/` — `coordinator.py` (bus broker, sqlite, health
  loop; `_LockedDB` proxy makes the shared connection thread-safe),
  `lifecycle.py` (spawn/stop; `/cmd/**` is the control topic),
  `worker_loop.py` (agent pass loop + retry engine), `agent.py`,
  `audit.py` (hash-chained per-swarm audit trail), `mesh_store.py` +
  `mesh_channels.py` (per-node mesh chat storage, hash-chained) +
  `mesh_envelope.py` / `mesh_roles.py` / `mesh_mentions.py` /
  `mesh_attachments.py` (the one envelope + chain rule with the 1 MB
  per-message body cap, the publish gate, mentions and wake notices,
  and the inline `[attachment: name]` block parser the thread API
  exposes as `attachments: [{name, kind}]`).
- `suijin/server/mesh/bus.py` — TCP pub/sub broker + client; loopback;
  broker stats via `BusBroker.stats`.
- `suijin/server/agent/lib/` — `supervisor.py` (detectors; production
  uses only the reflex assessor seam), `nodes/think_node.py` (prompt +
  decision node; the structural split is queued), `mesh.py`.
- `suijin/server/tools/lib/` — dispatch, http_replay (governed + raw,
  scope-gated), transport_guards (scope/rate/identity rails),
  findings, auth_session.
- `suijin/server/browser_service.py` — the ONE owner of Playwright
  launches (thread C, 2026-12-15): `launch()` headless by default,
  `jar_context(target)` (context born with the shared jar's cookies,
  read per call), `persistent_context`, and capture
  (`start_capture`/`stop_capture` → auto-saves
  `~/.suijin/browser/sessions/<target>.json`). The headed launch is
  capture ONLY; the mcp_playwright pack, browser daemon and watch
  recorder all route through it. CLI: `suijin capture start|stop <target>`.
- `suijin/server/providers/lib/__init__.py` — provider transports;
  `zai:`-prefixed models route authoritatively by prefix; retry cadence
  helpers (`is_retryable_transport_error`, `operator_retry_delay`) are
  shared by worker_loop and chat_operator.
- `suijin/server/confinement.py` — the ONE confinement opinion (thread F,
  2026-12-15): `jail_path` (tool-layer write targets, resolve-checked;
  `local_access=true` passes real paths outside the system floor),
  `executor_env` (HOME/TMPDIR always inside the agent's own engagement
  folder, both access modes), `wrap_exec` (OS jail when sandbox-exec exists
  and `executor_sandbox` is on, independent of local_access) and
  `confinement_status` (jailed + the honest reason when not). The terminal
  result's first line and the shell banner report the jail state; the
  agent prompt's host contract renders the live answer.
- `suijin/server/platform/lib/workspace.py` `LAYOUT` is the documented
  `~/.suijin` layout (one owner per folder); `tests/platform/test_runtime_layout.py`
  holds it to the dirs the code resolves. `cache/` is the only cache root.
- `suijin/server/box/` (hypervisor sandboxes) and `suijin/server/swarm/control_boxes.py`
  (the curses box manager): docker calls are pinned to the live daemon
  (`engine.docker_cli` / `engine.docker_host_pin`) so a sandboxed HOME cannot
  send them to a stale socket; `hypervisor.sandbox_start` restarts a stopped box;
  sandbox rows carry the owning `swarm` id as a field.
- Dual namespace: `suijin.modules.*` imports alias `suijin.server.*` via
  the meta-path unifier (`platform/lib/namespace_unifier.py`) — one
  module object per file; do not add new `suijin.modules` imports.

## Standing rules that shape the code

- `LOCAL-AGENT-RULES.md` (gitignored) — the anti-debt rules; rule 11 is
  the multi-agent coordination protocol (`agent-vault/agent-board.md`).
- Fix the class, not the instance. No silent swallows on state-changing
  code. Bounded-by-default caches. `/cmd/**` is the only control topic.
- Agent runtime data lives ONLY in `~/.suijin/`; engagement names never
  enter committed artifacts (`tests/ops/test_no_hardcode.py` enforces).

## Known debt (owned, ledgered — see bugs-ledger round 4 + agent-board)

- console_api split, think_node decision core, redteamer run-function
  split, providers retry consolidation — sequenced in the ledger with
  verification requirements.
- Liveness threshold drift (30s vs 90s) — two constants to unify.
- `suijin.modules.*` shim retirement (919 call sites) — cosmetic,
  unifier already dedupes.
