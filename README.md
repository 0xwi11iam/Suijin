# Suijin

<p align="center">
  <img src="assets/sui.png" width="220" alt="Suijin"/>
</p>

<p align="center">
  <strong>Autonomous red teaming — from recon to verified findings.</strong><br/>
  A modular, kernel-driven security automation platform for bug bounty hunters,
  pentest teams, CTF players, and security researchers.
</p>

<p align="center">
  <a href="https://github.com/0xwi11iam/Suijin"><img src="https://img.shields.io/badge/version-7.3.2-brightgreen?style=flat-square" alt="version"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-blue?style=flat-square" alt="license"/></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="python"/>
  <img src="https://img.shields.io/badge/platform-macOS%20·%20Linux%20·%20containers-lightgrey?style=flat-square" alt="platform"/>
  <a href="https://x.com/0xwi11iam"><img src="https://img.shields.io/badge/follow-@0xwi11iam-1D9BF0?style=flat-square&logo=x&logoColor=white" alt="x"/></a>
</p>

---

## Why Suijin

Most AI security agents produce plausible-sounding claims. Suijin is built
around evidence:

- **Verified findings only.** A finding is recorded when its proof of concept
  actually runs and the target returns the expected marker. The verifying
  output is captured as content-addressed, tamper-evident evidence and
  re-hashed when reports are generated.
- **Coverage over volume.** Suijin tracks what has been tested, remembers dead
  surfaces across engagements, and rotates attention when an agent tunnels on
  one endpoint.
- **Deterministic backups.** Accumulated HTTP evidence is analyzed for
  access-control and IDOR patterns regardless of what the model notices.
- **One operator, one terminal.** The Red Team TUI and scriptable CLI drive a
  single engagement end to end — no browser tab required.
- **Everything is a module.** The kernel, module tiers, and manifests make
  surfaces composable and cleanly removable.

> **Authorized security testing only.** Use Suijin only against systems you
> own or have written permission to test.

---

## Quick start

### Install

```bash
# one-line installer
curl -fsSL https://raw.githubusercontent.com/0xwi11iam/Suijin/main/install.sh | bash
```

<details>
<summary><strong>Other installation methods</strong></summary>

```bash
# pipx / uv
pipx install suijin

# with the Neo4j knowledge-graph backend (JSON is the default)
pipx install "suijin[kg]"

# with the browser layer (live cookie jar / auth capture)
pipx install "suijin[browser]"

# source checkout
git clone https://github.com/0xwi11iam/Suijin
cd Suijin
pip install -e .
```

Python **3.10+** is required. The core agent and toolchain run without a
browser or container runtime; optional extras add Chromium automation,
container isolation, or Neo4j.

</details>

### First run

```bash
suijin doctor     # verify Python, dependencies, and environment
suijin            # open the mode selector: Red Team · Settings · Exit
```

Try it safely against an onboard vulnerable lab first:

```bash
suijin lab up     # start the local multi-service target
suijin lab status # see running services and telemetry edges
suijin            # choose Red Team and point it at the printed local target
```

---

## Using Suijin

### Red Team TUI

Run `suijin` for the two-mode TUI:

1. **Red Team** — start a new engagement or resume a saved one. The live
   loop streams thinking, tool calls, and results, and supports operator
   guidance mid-run.
2. **Settings** — configure providers, models, keys, and runtime preferences.

Non-interactive entry points:

```bash
suijin tui "assess the authentication flow"   # run an engagement in this terminal
suijin daemon start "map the target"          # run detached; manage with ps/attach/stop
suijin resume                                 # continue an interrupted engagement
suijin load <bundle.sje>                      # resume from a saved bundle
suijin replay                                 # step through an engagement timeline
```

### Sessions and authentication

```bash
suijin auth                     # visible browser login, persistent cookie jar
suijin auth <target> --paste    # import a cookie header directly
suijin capture start <target>   # capture authenticated traffic
suijin capture stop <target>
```

Every agent request can reuse the shared authenticated session while keeping
its own engagement state isolated.

### Evidence and reporting

```bash
suijin reports                  # list engagement reports
suijin export                   # chain-of-custody evidence bundle + manifest
suijin compliance               # map findings to CWE / OWASP / ATT&CK
suijin ledger                   # tested-surface ledger with verdict age
```

---

## What's included

- **Autonomous engagement loop** — planning, recon, exploitation, validation,
  reporting, pause/resume, crash-safe sessions, and journal replay.
- **Toolchain** — 138+ bundled modules and packs covering recon, web, cloud,
  binary, exploitation, and evidence workflows, all routed through one
  capability and guardrail layer.
- **Provider routing** — configurable model providers with fallback, per-role
  model routing, retry handling, and cost/token accounting.
- **Knowledge** — local knowledge bases, recipe and wordlist hubs, a graph
  knowledge base, and an engagement ledger that remembers dead ends.
- **Labs** — an onboard multi-service target with chained vulnerabilities,
  decoys, and flags for training and benchmarking.
- **Benchmarking** — graded lab runs and scoring to measure whether a prompt,
  module, or model change actually improved the agent.
- **The Box** — a sealed Linux environment with Suijin and its toolchain,
  including drift detection and one-way host-to-box sync.

### The Box

```bash
suijin box build      # create and provision the sealed box (resumable)
suijin box            # manager TUI: live build, drift, tools, destroy
suijin box enter      # drift check, then the Suijin menu inside the box
suijin box shell      # bash shell inside the box
suijin box status     # engine, sync, and tool state
suijin box refresh    # re-sync host config, packs, and prompts
suijin box stop       # stop the box (data preserved)
suijin box start
suijin box destroy    # archive engagements, then confirm destruction
```

Or adopt a container you already run:

```bash
suijin box adopt <name>
suijin box unadopt
```

Adopted containers are never deleted — destroy removes only Suijin's
footprint inside them. Engines: OrbStack on macOS, Docker elsewhere; the
choice persists and can be pinned with `container.engine` in
`config.json`.

---

## Architecture

Suijin is a small, pure-stdlib kernel that composes optional modules at boot.

```
┌──────────────────────────────────────────────────────┐
│  surfaces: CLI · Rich TUI · keyed API · gateway      │
├──────────────────────────────────────────────────────┤
│  recommended modules: redteam · knowledge · ops     │
│  providers · 138+ tool packs …  (disableable)        │
├──────────────────────────────────────────────────────┤
│  core: platform · tools · agent · console            │
├──────────────────────────────────────────────────────┤
│  kernel (stdlib-only)                                │
│  contracts · context · events · registry · jobs      │
│  vfs · security · config · health · journal · errors │
└──────────────────────────────────────────────────────┘
```

- **Kernel** (`suijin/kernel/`) — module lifecycle, dependency DAG, config
  shadowing, health, journal, permissions, and a sandboxed virtual file
  layer. It imports nothing outside the standard library.
- **Modules** (`suijin/modules/`, `suijin/server/`) — everything else is a
  module with a manifest declaring tier, dependencies, permissions, and
  provided services. Disabling a module removes its tools and surfaces on the
  next boot.
- **Engagement state** lives under `~/.suijin/`: journals, findings,
  evidence, reports, sessions, caches, and configuration. Engagements are
  folder-based, so deleting a folder removes the engagement cleanly.
- **Confinement** — agent-controlled subprocesses run inside the platform
  jail (macOS `sandbox-exec`, Linux Landlock) with HOME and temp directories
  redirected into the engagement workspace.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full design and module
contract.

---

## Extending Suijin

A module is one folder, one manifest, and one entry point:

```text
my-module/
├── plugin.json
└── __init__.py
```

```json
{
  "id": "my-module",
  "version": "1.0.0",
  "tier": "installed",
  "requires": ["platform"],
  "provides": ["my.service"],
  "entry": "my_module:MyModule",
  "permissions": ["network"],
  "description": "My module"
}
```

```python
from suijin.kernel.contracts import Module, Tier


class MyModule(Module):
    id = "my-module"
    tier = Tier.INSTALLED

    def register(self, ctx):
        ctx.register_service("my.service", lambda: make_it())

    def start(self, ctx):
        ctx.register_tool("my.scan", self._scan, owner=self.id)

    def stop(self, ctx):
        pass

    def _scan(self, args, ctx):
        return "result"
```

```bash
suijin module init my-module          # scaffold a pack
suijin module install ./my-module     # validate and install
suijin modules                        # list loaded modules and tiers
```

Community modules live in `~/.suijin/modules/` and can be enabled,
disabled, or uninstalled without touching the core install.

---

## Configuration

- **Config file:** `~/.suijin/config.json` or the workspace `config.json`
  (layered: kernel defaults → module → user → environment).
- **Workspace:** `~/.suijin/` (override with `SUIJIN_WORKSPACE`), with
  `engagements/`, `logs/`, `artifacts/`, `cache/`, and `config/`.
- **Secrets** stay local: `config.json`, API keys, credentials, and
  engagement data are never committed.
- **Inspect effective config:** `suijin config show` (secrets redacted),
  `suijin config validate`, `suijin env`, `suijin providers --test`.

Optional browser tooling uses Playwright/Patchright; install it with
`pip install "suijin[browser]"` and `playwright install chromium`.

---

## CLI reference

| area | commands |
|---|---|
| engagements | `engage` `exploit` `resume` `load` `plan` `replay` `theater` `panic` |
| runners | `tui` `daemon` `suijind` `ps` `attach` `stop` `gateway` |
| intel & auth | `auth` `capture` `browser` `bb-scope` `ledger` `ingest` |
| knowledge | `kg` `kb` `pull` `creds` `recipes` `wordlist` `skills` `prompt` `profile` |
| toolkit | `tools` `capability` `modules` `module` `pack` `install` `market` |
| workspace | `workspace` `sessions` `reports` `export` `clean` |
| evaluation | `lab` `bench` `system` `tokens` |
| isolation & ops | `box` `sandbox` `api` `doctor` `selftest` `status` `version` `env` `providers` `setup` `config` `notify` `compliance` `rules` `policy` `authorize` `debug` |

Run `suijin <command> --help` for options.

---

## Safety and scope

- **Authorization first.** Load program rules or authorization metadata with
  `suijin authorize` / `suijin bb-scope` before testing real targets.
- **Guardrails are enforced in the tool layer** — scope, rate limits,
  blocked tools/arguments, and capability checks apply regardless of what the
  model requests.
- **Process confinement** is enabled by default where the platform supports
  it and fails closed on Linux when the jail cannot be established.
- **Start with the labs** under `suijin lab` until your workflow and
  provider configuration are dialed in.

Do not point Suijin at systems you do not own or lack written permission to
test. Unauthorized access is illegal; you accept full responsibility for
what you run.

---

## Development

```bash
git clone https://github.com/0xwi11iam/Suijin
cd Suijin
python -m venv .venv && source .venv/bin/activate
pip install -e .
pytest                 # backend test suite (see pyproject.toml for markers)
ruff check .           # lint
```

- [CONTRIBUTING.md](CONTRIBUTING.md) — contribution workflow
- [DEVELOPERS.md](DEVELOPERS.md) — local development notes
- [ARCHITECTURE.md](ARCHITECTURE.md) — kernel and module design
- [SECURITY.md](SECURITY.md) — reporting vulnerabilities
- [CHANGELOG.md](CHANGELOG.md) — release history

---

<p align="center">
  <sub><strong>Authorized security testing only.</strong> Never test a system you do not own or have permission to test.</sub><br/>
  <sub>Licensed under AGPL-3.0-or-later · Suijin · by 0xwi11iam (William Jiang)</sub>
</p>
