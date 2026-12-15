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

- Backend suite: `pytest suijin/tests` (repo venv `.venv/bin/python`).
  Last full counts: see `agent-vault/sessions.md` latest entry — the
  number moves every round; do not trust this line, trust the last run.
- Frontend: `vitest` (108 as of 2026-12-13) + `tsc --noEmit` (0 errors).
- Chat composers (hero + printer) share `model-effort-picker.tsx`; a chat's model/effort
  pick stores `runtime_pick` on the session meta and `_chat_generate` overlays it onto the
  routed config (effort rides `intelligence`). Thinking duration = the journal's real
  started/ended stamps or NO number (never invented); `thinking-duration.ts` is the pure half.
- Composer attachments: ONE model (`console-ui/src/console/composer-attachment-model.ts`)
  — the chat composer and the hero both render it; chat accepts images + text/code (they
  ride the message to `validate_attachments`), engagements accept text only (inbox upload).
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
- `suijin/server/providers/lib/__init__.py` — provider transports;
  `zai:`-prefixed models route authoritatively by prefix; retry cadence
  helpers (`is_retryable_transport_error`, `operator_retry_delay`) are
  shared by worker_loop and chat_operator.
- `suijin/server/confinement.py` — write jail; `jail_path` is
  resolve-checked; `local_access=true` (default) passes real paths
  outside the system floor (operator ruling).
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
