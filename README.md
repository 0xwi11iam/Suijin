<p align="center">
  <img src="assets/sui.png" width="300" alt="Sui"/>
</p>

<h1 align="center"><b>Suijin</b></h1>

<p align="center"><i>Your team of fully autonomous web app pentesters and red teamers for any situation.</i></p>
<a href="https://www.star-history.com/?repos=0xwi11iam%2Fsuijin&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=0xwi11iam/suijin&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=0xwi11iam/suijin&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=0xwi11iam/suijin&type=date&legend=top-left" />
 </picture>
</a>
<p align="center">
  <img src="https://img.shields.io/badge/v7.3.1-suijin-brightgreen?style=flat-square" alt="version"/>
  <img src="https://img.shields.io/badge/license-AGPL%20v3-blue?style=flat-square" alt="license"/>
  <img src="https://img.shields.io/badge/python-3.10%2B-306998?style=flat-square&logo=python&logoColor=white" alt="python"/>
  <a href="https://x.com/0xwi11iam"><img src="https://img.shields.io/badge/follow-@0xwi11iam-1DA1F2?style=flat-square&logo=x&logoColor=white" alt="x"/></a>
</p>
---

<details>
<summary><b> Developer's Note and Practical Note</b></summary>

⭐️ **Please leave a star if you liked Suijin!**

Hello and thanks to everyone who's reading this! I'm William, the dev behind Suijin. It's taken months to build Suijin and it is the culmination of my knowledge of web app pentesting and systems knowledge.

Glad to see that you might be giving Suijin a change to help you with your pentesting workflows or bug bounty hunting!

I personally use Suijin almost every day, mostly benchmarking runs and real engagements and it has shown real results and found many CVEs and earned me lots of real-world reputation with bug bounty programs and vulnerability disclosure programs.

But on a practical note, Suijin is still very much in development and I am actively building and shipping improvements and bug fixes.

If you do encounter any bugs or issues please open an issue or email me directly at jiangwilliam30@gmail.com or DM me on X @0xwi11iam. If you'd like to, pull requests are accepted and greatly appreciated.

Thank you so much!
<p align="center">
  made with ❤️ by 0xwi11iam
</p>
<p align="center">
  <img src="assets/hamster.png" width="150" alt="pfp"/>
</p>

&nbsp;
</details>

&nbsp;

## Star History

<p align="center">
  <a href="https://star-history.com/#0xwi11iam/Suijin&Timeline">
    <picture>
      <source media="prefers-color-scheme: dark" srcset="https://api.star-history.com/svg?repos=0xwi11iam/Suijin&type=Timeline&theme=dark" />
      <source media="prefers-color-scheme: light" srcset="https://api.star-history.com/svg?repos=0xwi11iam/Suijin&type=Timeline" />
      <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=0xwi11iam/Suijin&type=Timeline" width="640"/>
    </picture>
  </a>
</p>

⭐️ **[Leave a star if you liked Suijin!](https://github.com/0xwi11iam/Suijin/stargazers)**


## The short version

You point it at a target. It maps the landscape, splits the work into
lanes, and spawns a swarm of specialists that hunt in parallel — recon,
exploitation, post-exploitation, report. When one of them says it found
something, Suijin doesn't take its word for it: **the exploit runs, the
target answers, and only then does a finding exist.** No marker in the
response, no finding — just the exploit and its output, attached, so
you can see exactly why it failed.

Meanwhile the system watches what the model misses. Credentials that
return different responses for the same object become IDOR findings
whether the model noticed or not. Agents tunneling on one endpoint get
told to rotate: *"68% of your last actions target Search &
Redirectors. 5 product families untested. Pick one."*

You watch all of it from a browser cockpit built for the job — and the
whole swarm fits in one tab.

<p align="center">
  <img src="assets/dashboard_demo.png" width="900" alt="the Suijin operator console — agent cards, details, overview with the Sui mascot, mesh feed, and the command line"/>
</p>

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/0xwi11iam/Suijin/main/install.sh | bash
```

<details>
<summary><b> every other way</b></summary>

```bash
# pipx / uv (installable package)
pipx install suijin

# with the Neo4j knowledge-graph backend (json is the default)
pipx install "suijin[kg]"

# manual
git clone https://github.com/0xwi11iam/Suijin
cd Suijin && pip install -e .

# dev install (live local copy)
pip install -e ".[dev]"
```

Running Suijin **inside a container**? Don't docker-build an image —
install on your machine with any method above, then read **The Box**:
`suijin box build` gives you the turnkey containerized Suijin (tools
and all) in one command.

</details>

## The console

Open the cockpit:

```bash
suijin web          # http://127.0.0.1:8790
```

Everything happens here. The pages, in the order you'll use them:

**Chats** — direct conversation with Suijin. Every tool call and every
result renders as raw JSON — exactly what the model saw, nothing
dressed up, nothing hidden. Chats can also read Suijin's own live
data on request: running swarms, the agent roster, findings,
engagements.

**Swarm** — the deployment page. Name it, point it at a target, choose
host/boxed workers and the engine, spawn. Each lane you write queues
as real work, and idle agents claim lanes automatically, oldest first —
the workforce fills the queue by itself, in parallel, without you
assigning anything. Add more lanes while the hunt runs; running agents
pick them up the moment they're free. Every swarm gets its own **This
Swarm** page: live uptime, the agent roster with heartbeats, findings,
machine stats sampled as it hunts.

**The leader** — every swarm has a leader chat. Talk to it like any
chat; it directs the workers, reads their journals, verifies their
claims, and reports back. Divert attention hands it a specific agent
to look into.

**Mesh** — the swarm's conversations in one place. Group chat across
all agents, private DMs per agent, your own operator messages in the
same timeline. Every message is stored in its owner's folder and
hash-chained — tamper-evident, no shared pool, no cross-contamination
between agents.

**And the rest** — Findings (verified, triaged, impact-assessed),
Engagements (every run with its journal and evidence), Data, Files,
Skills, Plugins, Memory, Settings. The full surface.

Every action — spawn, steer, pause, stop, delete, divert — is written
to the swarm's tamper-evident audit chain as it happens.

## The terminal, when you want it

The browser is the cockpit. The terminal is there for the heavy parts.

```bash
suijin swarm hunt "find auth bugs in the image-sharing api" --host 4 --boxed 4
suijin swarm console    # live terminal dashboard — lanes, board, per-agent views
suijin operator         # the keyboard-first operator tui
```

### The intelligence that stops wasted work

- **Prior-work gate** — `suijin swarm intent` refuses work that
  re-derives an ABANDONED/REPORTED finding from past engagement
  catalogs (`--force` overrides with a note).
- **The tested ledger** — `mark_dead(region, reason)` broadcasts a
  dead surface to every peer; peers skip it in their next prompt.
  Verdicts age — older than `ledger_retest_days` (default 90) they
  flip to *consider retesting*. Sites change; a year-old dead verdict
  is not gospel. `suijin ledger [target]` shows the book.
- **Fixation guard** — an agent hammering a ledger-dead region 4+ of
  its last 6 turns gets its own drop-it corrective injected. No
  operator steering needed.
- **Idle autopilot** — empty queue, idle agents, facts on file →
  follow-up intents queued from what's been found (hourly cap).

### Trust the output

A finding only counts when its POC ran and the target produced the
expected marker — unique, target-derived strings; `200 OK` proves
nothing. Confirmed findings capture their verifying output as
**tamper-evident, content-addressed evidence** — the report re-hashes
every proof at generation time and flags drift, so what you submit is
provably what you verified. Severity is honest by construction: the
system caps claims whose evidence only shows information-class output.

**The system catches what the model misses.** Every HTTP request feeds
an observation engine that deterministically detects IDOR and access
control gaps from accumulated evidence — different credentials getting
different responses for the same object surfaces as a finding the
model can't ignore. When a vulnerability class is detected, sub-agents
get the specialist's doctrine: the IDOR expert tests cross-account
systematically, the injection expert knows the filter evasion playbook.

### Sessions: authenticated by default

`suijin auth` opens a live browser with a persistent profile — log in
to anything, any number of sites; the jar snapshots automatically and
every agent tests as the logged-in user from its next request.
`suijin auth <target> --paste` for cookie strings; `--check` heartbeats
a session.

## Who it's for

- **Bug bounty hunters** — load the program rules, point Suijin at
  in-scope targets, get back verified findings with the receipts.
- **Pentest teams** — one agent per target, or a whole team on one
  target. They split lanes, share dead ends, and never re-burn a
  payload a peer already ruled out.
- **CTF players** — flip the profile and the doctrine changes: the
  flag is the objective, persistence prioritised over tidiness.
- **Security researchers** — an agent platform that grades itself:
  onboard labs with chain-verification tests and bench scoring, so
  "did my change make the agent better" is a number, not a vibe.

## Comparison

| | Suijin | non-specialised agents |
|---|---|---|
| Findings are | **terminal-verified POCs** | model claims |
| Ending the run | **structurally refused** while surfaces are untested | up to the model |
| Parallel agents | **session mesh** — lane claims, shared dead ends, cross-target isolation | separate chats |
| Confirmed findings | **auto-propagate to peers** (blackboard) | each agent hoards |
| Target coverage | **product-family landscape** — "1/10 families explored", then told to rotate | one endpoint at a time |
| IDOR / access control | **deterministic from accumulated evidence** | model has to notice |
| Sub-agents | **vuln-class specialists** (9 profiles: idor, injection, ssrf, authn…) | general workers |
| Dead credentials | **scrubbed on resume** | carried forever |
| Dead ends | **remembered cross-engagement** | re-tried tomorrow |
| The operator | **one browser cockpit** — chats, swarms, mesh, findings, files | N terminals |

<h2 align="center">Under the hood</h2>

Suijin is two programs and a contract between them: a Python backend
that runs the hunt, and a TypeScript console that shows it. They talk
over one HTTP/JSON API and one TCP bus.

**The backend** (`suijin/`) — Python 3.10+:

- `server/web` — the FastAPI layer: sessions, chat turns, the swarm
  API, findings, the confined file system, and the console's server
  side
- `server/swarm` — the coordinator, the registry (every swarm is a
  folder under `Targets/<target>/swarms/` with its definition, its
  agents and its hash-chained audit trail on disk), the spawn path,
  and the audit module
- `server/agent` — the agent runtime: the thinking/decision loop, the
  observation engine (deterministic IDOR and access-control
  detection), the vuln-class specialist profiles, the prompt machinery
- `server/tools` — the toolchain: every tool the agents can call,
  dispatched through guardrails and policy, with the live catalog
- `server/box` — the hypervisor: warm piles, engine probing, drift
  detection, the one-way host-to-box sync
- `server/mesh` — the TCP bus and its bridge to the classic file chat

**The console** (`server/web/console-ui/`) — Vite + React + TypeScript
+ Tailwind. It renders whatever the backend reports and invents
nothing: raw JSON from the model, real roster and heartbeat data, real
findings. Builds to stable filenames served straight from `dist/`.

**Storage is the file system.** Engagements are folders — journal,
evidence, exploits, findings, home. Swarm definitions are JSON. The
work queue and roster live in one SQLite database. Delete a folder,
delete the swarm — nothing hides in a service.

## Safety first

New to it — or new to the agent? Run it against the onboard lab: a
multi-service target (15 named services behind a gateway/auth/core
plane, ~100+ vulnerability instances, cross-service chains, decoys, 22
flags) that runs on your machine. Sharpen against something that can't
get you arrested.

```bash
suijin lab up
suijin
press 1
target: 127.0.0.1:6000
```

## The Box

A sealed linux container that runs Suijin and its whole toolchain.
Your device stays untouched: nothing installs on the host beyond
Suijin itself, engagements live on the box's own disk, and the agent,
its tools and its network activity all stay contained. Bare `suijin`
keeps working exactly as before — the box is a choice, not a
migration.

**Engines.** OrbStack on macOS, Docker everywhere else — full
compatibility with both. When both are installed, the first screen
lets you pick (the choice persists).

**The commands.**

```bash
suijin box build      # create + provision (kali, suijin, 40+ tools) — resumable
suijin box            # manager tui: live build screen, drift, tools, destroy
suijin box enter      # drift check → the Suijin menu inside the box
suijin box shell      # straight into a bash shell inside the box
suijin box status     # one-glance state: engine, sync, tools
suijin box refresh    # re-sync host config/packs/prompts → box
suijin box stop       # stop it (data kept)
suijin box start      # start it again
suijin box destroy    # archives engagements to the host, typed confirm
```

**Bring your own container.**

```bash
suijin box adopt <name>    # provision Suijin into a container you already run
suijin box unadopt         # back to the managed box
```

Adopting is the escape hatch: Suijin provisions into *your* container
and **never deletes it**. Destroy on an adopted container removes only
Suijin's footprint inside; the container survives.

**What you get, guaranteed.**

- one-way sync: your config, packs, prompts and provider keys flow
  into the box; nothing the box generates ever flows back
- every tool lands on PATH in every shell — login, interactive,
  `box shell` (pip user bins, Go bins, the gcloud SDK, sbin)
- the toolchain installs from declared fallback chains (apt →
  pip/go/vendor), resuming per stage and per tool
- entering detects drift against the last sync and offers to fix it
- TLS-intercepting networks (school/corporate filters) just work: your
  host trust anchors install into the box automatically
- `suijin box build` after a host `git pull` is active in the box
  instantly (editable, live-mounted)

**Config keys** (in `config.json` under `container`, all optional):

| key | meaning |
|---|---|
| `engine` | `"orb"` or `"docker"` — otherwise auto-detected per platform |
| `tools` | override the default tool list |
| `name` | the adopted container name (set by `suijin box adopt`) |
| `docker_context` | pin the docker daemon to use |

Environment overrides: `SUIJIN_CONTAINER_ENGINE`, `SUIJIN_DOCKER_CONTEXT`.

<details>
<summary><b> CLI reference</b></summary>

| group | verbs |
|---|---|
| engage | `engage` `exploit` `resume` `load` `plan` `replay` `panic` |
| operator | `operator` `tui` `attach` `ps` `stop` `daemon` `suijind` `mesh-port` |
| console | `web` — the browser cockpit (`--port`, default 8790) · `api` — the keyed read-only API (8741) |
| swarm | `hunt` `spawn` `intent` `say` `status` `control` `console` `stop` |
| knowledge | `kg` `kb` `recipes` `wordlist` `pull` `creds` `bb-scope` |
| workspace | `workspace` `sessions` `reports` `export` `clean` |
| system | `doctor` `selftest` `status` `version` `env` `providers` `config` `install` `lab` `bench` `pack` `capability` `tools` `modules` `module` `skills` `profile` `prompt` `theater` `market` `gateway` `tokens` `rules` `policy` `notify` `compliance` `authorize` `box` `complexity` |

</details>

---

<p align="center">
  <sub><b>Authorized security testing only.</b><br/>
  Never point Suijin at a system you do not own or lack written
  permission to test. Unauthorized access is illegal — you accept full
  responsibility for what you run.</sub>
</p>

<p align="center"><sub>Licensed under AGPL v3.0 · Suijin · By 0xwi11iam (William Jiang)</sub></p>
