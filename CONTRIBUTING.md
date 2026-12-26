# Contributing to Suijin

Thank you for your interest in contributing! Suijin is an autonomous red-team security platform. This guide covers everything you need to start contributing.

## Developer Setup

### Prerequisites

- **Python 3.10+** (developed on 3.14, CI tests 3.10/3.11/3.12)
- **macOS / Linux only — Windows is NOT supported**
- **API key** (DeepSeek recommended; HuggingFace, Gemini, Anthropic also supported)

### Quick Start

```bash
git clone https://github.com/0xwi11iam/Suijin.git
cd Suijin
python3 -m venv .venv && source .venv/bin/activate
pip install -r suijin/requirements.txt

# Set your API key
echo "DEEPSEEK_API_KEY=sk-..." > suijin/.env

# Verify setup
python3 -m pytest suijin/tests/ -q
```

### Project Structure

```
suijin/
├── kernel/         # the OS core (boot, registry, context) — stdlib-only
├── server/         # the code: agent, tools, providers, redteam, box, api, platform
├── modules/        # 138 tool packs + one-line shims to suijin.server.*
├── lab/            # deliberately vulnerable labs (`suijin labs`)
├── tests/          # pytest suite (280 files, ~3,700 tests)
└── main.py         # TUI entrypoint (Docker ENTRYPOINT)
```
The full layout and the module system live in ARCHITECTURE.md. The agent
workspace is `~/.suijin` (config/ + engagements/ + logs/ + cache/).

## Development Workflow

### Running Tests

```bash
# Full suite (a few minutes)
python3 -m pytest suijin/tests/ -q

# Specific file
python3 -m pytest suijin/tests/tools/test_tools.py -v

# Skip slow/AI tests
python3 -m pytest suijin/tests/ -q -m "not slow and not ai"

# With coverage
python3 -m pytest suijin/tests/ --cov=suijin --cov-report=term-missing
```

### Linting & Type Checking

```bash
# Ruff (configured in pyproject.toml)
pip install ruff
ruff check suijin/
ruff format --check suijin/

# Pyright (configured in pyproject.toml)
pyright suijin/
```

### Pre-commit Hooks

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```

## Architecture

### Red Team Pipeline

```
main.py -> redteamer.py -> LangGraph State Machine
  ├── initialize     # Load config, skills, tools
  ├── think          # LLM ReAct loop with 7 action types
  ├── execute_tool   # Dispatch through the tool route table (dispatch.py)
  └── generate_response  # Format output, update audit trail
```

### Key Design Decisions

See [`docs/adr/`](docs/adr/) for Architecture Decision Records:
- [ADR-001](docs/adr/001-langgraph-over-asyncio.md) — Why LangGraph instead of raw asyncio loop
- [ADR-002](docs/adr/002-json-kg-over-neo4j.md) — Why JSON knowledge graph instead of Neo4j

## Adding a New Tool

1. Scaffold a pack: `suijin module init` (a folder with manifest.json + main.py under `suijin/modules/`)
2. The loader discovers it; tool routing is declared in the manifest (see ARCHITECTURE.md)
3. Add skill definition in `suijin/skills/` if it's an attack technique
4. Add tests in `suijin/tests/`

## Adding a New Attack Pattern Detector

Detectors live with the observation engine under `suijin/server/agent/lib/observation/`;
follow the existing detector's shape and add tests beside it.

## Code Style

- **Line length**: 120 characters
- **Quotes**: Double quotes (configured in ruff)
- **Error handling**: No bare `except:` — always `except Exception` with logging
- **Types**: Use `from __future__ import annotations` for forward references
- **Constants**: one constants module per concern — never hardcode model IDs, ports, or thresholds
- **Config**: validate with the config models under `suijin/server/platform/lib/`
- **Paths**: the workspace is `~/.suijin` — resolve everything through `suijin/server/platform/lib/workspace.py`

## Commit Conventions

```
feat(scope): description      # New feature
fix(scope): description       # Bug fix
refactor(scope): description  # Code restructuring
test(scope): description      # Test additions/changes
docs(scope): description      # Documentation
chore(scope): description     # Build, CI, deps
```

## CI/CD

GitHub Actions runs on every push:
- **Matrix**: Python 3.10, 3.11, 3.12
- **Tests**: pytest with coverage
- **Lint**: ruff check
- **Security**: pip-audit dependency scan

See `.github/workflows/ci.yml`.

## Questions?

Open an issue on GitHub or start a discussion. For security-sensitive matters, see [SECURITY.md](SECURITY.md).
