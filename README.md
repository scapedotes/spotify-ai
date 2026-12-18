# Spotify AI Analytics

Personal Spotify analytics, listening-memory (PostgreSQL + `pgvector`), and natural-language music assistant — paired with a self-sufficient **VS Code Copilot + DeepSeek v4.1 Flash + Multi-Agent Dynamic Workflow** automation stack.

**Stack:** Python 3.14 · FastAPI · PostgreSQL 17 + `pgvector` · SQLAlchemy 2.0 · HTMX · `uv` · OpenCode · GitHub Agentic Workflows (`gh-aw`)

---

## 1. Repository Setup & Quick Start

### Local Dev Stack (Zero Secrets / Throwaway Docker DB)

```bash
uv sync                    # Install Python 3.14 dependencies
bash scripts/dev_up.sh     # Starts pgvector DB (:5433) -> migrations -> fixture -> serves :8765
```

### Real Database (Cloud SQL / `.env`)

```bash
cp .env.example .env       # Fill in CLOUD_PROVIDER, DB, Spotify OAuth, and LLM keys
uv sync
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

### Quality Gates (Required Before Every Commit)

```bash
uv run ruff format --check && uv run ruff check
uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke
```

> Always invoke Python via `uv run` (never bare `python`/`pytest`). Do not use `from __future__ import annotations` or `# type: ignore`. See [AGENTS.md](AGENTS.md) for the full rulebook and [docs/dataset-and-operations.md](docs/dataset-and-operations.md) for dataset counts, migrations, and deployment details.

### Layout at a Glance

```text
.github/
  agents/       # Copilot custom agents (orchestrator, coder, reviewer, cleaner, bridge, analyst)
  prompts/      # Slash-command prompt actors (/dynamic-workflow, /pr-autopilot, /deepseek-task, /cleaner)
  scripts/      # DeepSeek v4.1 multi-agent engine, task runner, OpenCode Go proxy, repo migrator
  workflows/    # GitHub Actions + gh-aw Copilot BYOK autonomous workflows
  deepseek-tasks.yml
.opencode/
  agent/        # OpenCode subagents (orchestrator, security-sentinel, test-smith, cleaner, ...)
  workflows/    # TypeScript dynamic workflows (agentic-deepseek-swarm, review-diff, model-consensus, qa-smoke)
.vscode/        # Copilot Chat settings, MCP servers (mcp.json), one-click tasks (tasks.json)
src/spotify_ai/ # FastAPI app, analytics, AI router, runtime LLM rails, pgvector memory, HTMX web UI
tests/          # Offline unit, property-based (Hypothesis), workflow contract, and Playwright E2E tests
```

---

## 2. How Copilot, Dynamic Workflows & Concurrent Auto Tasks Are Wired

The automation layer works both **locally inside VS Code** and **autonomously in GitHub Actions** using the same agents, prompts, and OpenCode Go **DeepSeek v4.1 Flash** (`deepseek-v4.1-flash`) + **GLM 5.3 Flash** (`glm-5.3-flash`) cleaner tier.

```text
VS Code / Copilot Chat (.vscode/settings.json + .github/agents + .github/prompts)
   ├── MCP: dynamic-workflow (127.0.0.1:4098/mcp) ──► fanout / pipeline / DAG / MoA / Headroom
   ├── MCP: hindsight        (127.0.0.1:8888)     ──► repo memory & knowledge pages
   ├── MCP: codegraph        (stdio)              ──► call-graph & blast-radius search
   ├── MCP: github & ado-remote-mcp               ──► PRs, issues, Azure DevOps work items
   └── Model Bridge          (127.0.0.1:4097)
         ├── /smart/v1     ──► hermes-auto | hermes-fast | hermes-deep | hermes-review | hermes-local
         ├── /opencode/v1  ──► OpenCode Go (deepseek-v4.1-flash, glm-5.3-flash)
         └── /litellm | /9router | /azure | /hermes | /ollama | /agy

GitHub Actions & gh-aw (.github/workflows/)
   ├── deepseek-dynamic-workflow.yml ──► 4-phase Multi-Agent Swarm (Plan -> Parallel -> Critic -> Synthesize)
   ├── deepseek-task.yml             ──► Configured DeepSeek tasks (.github/deepseek-tasks.yml)
   ├── opencode.yml & opencode-variants.yml ──► PR review, /oc replies, analysis & autonomous coding PRs
   ├── deepseek-harness.yml & deepseek-cr.yml ──► DeepSeek Harness + Code Review Marketplace actions
   └── aw-{dynamic-orchestrator,coding,review,analysis,ui-audit}.md ──► gh-aw Copilot BYOK sandboxes
```

### Component & Capability Matrix

| Layer | Files / Endpoint | Primary Model(s) | Capabilities |
|---|---|---|---|
| **Copilot Custom Agents** | `.github/agents/*.agent.md` | VS Code Copilot / BYOK Bridge | Self-sufficient coding (`auto-coder`), adversarial review (`code-reviewer`), multi-slice orchestration (`workflow-orchestrator`), multi-agent swarm & debate (`swarm-coordinator`), evidence-first auditing (`codebase-auditor`), cheap tidy-ups (`cleaner`), rail diagnostics (`hermes-bridge`), cross-repo ops (`multi-repo-ops`), architecture audit (`repo-analyst`). |
| **Copilot Prompt Actors (Slash Commands)** | `.github/prompts/*.prompt.md` | Bound to specialist agents | `/swarm`, `/autosolve`, `/agent-debate`, `/swarm-review`, `/ci-autofix`, `/dynamic-workflow`, `/pr-autopilot`, `/permanent-task-actor`, `/deepseek-task`, `/cleaner`, `/model-router-check`, `/repo-switch-audit`. |
| **DeepSeek v4.1 Agentic Dynamic Workflow** | `.github/workflows/deepseek-dynamic-workflow.yml`<br>`.github/scripts/deepseek_dynamic_agent.py` | `deepseek-v4.1-flash` + `glm-5.3-flash` | **Auto-attaches to every PR.** Runs a **5-phase** concurrent swarm: Planner → parallel specialists (with retry + GLM fallback) → **Inter-Agent Peer Dialogue bus** → Adversarial Critic (honest verified/unverified tracking) → **Coder ↔ Reviewer ↔ Verify Auto-Solve** & Synthesizer. |
| **Configured DeepSeek Tasks** | `.github/deepseek-tasks.yml`<br>`.github/scripts/run_deepseek_task.py` | `deepseek-v4.1-flash` / `glm-5.3-flash` | Secret-safe bounded context assembly + one-shot audits (`spotify-health-audit`, `repo-health-audit`, `analytics-query-review`, `ui-chat-review`, `ci-test-triage`, `docs-consistency`, `cleaner-pass`, `custom`). |
| **OpenCode Dynamic Workflows** | `.opencode/workflows/ai-tools/*.ts`<br>`.opencode/agent/*.md` | `opencode-go/deepseek-v4.1-flash` + `glm-5.3-flash` | TypeScript multi-phase swarms: `agentic-deepseek-swarm.ts` (5-phase swarm with peer dialogue), `swarm-autosolve.ts` (Coder ↔ Reviewer ↔ Test loop), `review-diff.ts`, `model-consensus.ts`, `qa-smoke.ts`. |
| **GitHub Agentic Workflows (`gh-aw`)** | `.github/workflows/aw-*.md` + `.lock.yml` | Copilot BYOK → `deepseek-v4.1-flash` | Sandboxed AWF workflows for multi-agent orchestration (`aw-dynamic-orchestrator`), autonomous coding (`aw-coding`), PR review (`aw-review`), weekly repo analysis (`aw-analysis`), and Playwright UI audit (`aw-ui-audit`). |
| **Local Dynamic Workflow MCP & Bridge** | `127.0.0.1:4098/mcp` & `127.0.0.1:4097` | Multi-provider failover | Exposes `workflow_fanout`, `workflow_pipeline`, `workflow_dag`, `workflow_moa`, Headroom compression, Graphify, and 8 OpenAI-compatible provider routes with zero secrets in repo files. |
| **Runtime App LLM Rails** | `src/spotify_ai/ai/runtime_llm.py`<br>`src/spotify_ai/api/llm_routes.py` | 12 provider rails | Live chat/model picker supporting `opencode_go`, `opencode`, `hermes`, `ollama`, `litellm`, `9router`, `deepseek`, `vertex_ai`, `openai`, `anthropic`, `xai`, and `openrouter`. |
| **Cross-Repo Pack Migrator** | `.github/scripts/migrate_ai_config.py` | Stack-aware (Python/Node/Android/Web) | Clones this entire Copilot / OpenCode / DeepSeek workflow pack into any other repo with stack-tailored tasks, instructions, and VS Code configs. |

---

## 3. Direct Usage Guide

### A. Inside VS Code Copilot Chat

1. Open the repo in VS Code — `.vscode/settings.json` automatically loads `.github/agents/`, `.github/prompts/`, `.github/instructions/`, and auto-starts the MCP servers in `.vscode/mcp.json`.
2. Pick an agent (`swarm-coordinator`, `workflow-orchestrator`, `auto-coder`, `code-reviewer`, `codebase-auditor`, `cleaner`, `hermes-bridge`) or type a slash command directly in Copilot Chat:
   - `/swarm <objective>` — concurrent multi-agent swarm with inter-agent peer dialogue & verification
   - `/autosolve <objective>` — closed Plan → Code → Adversarial Review → Auto-Fix → Test loop until green
   - `/agent-debate <question>` — Architect vs Risk Challenger vs Pragmatist peer rebuttal & verdict
   - `/swarm-review [origin/master]` — 5-phase parallel PR review with peer cross-check & fix handoff
   - `/ci-autofix [PR or test]` — parallel CI failure diagnosis, minimal fix, and local verification
   - `/dynamic-workflow <objective>` — sweep → plan → parallel specialist fan-out → verify → report
   - `/pr-autopilot <PR>` — review diff, diagnose CI, apply minimal fixes, verify merge readiness
   - `/deepseek-task spotify-health-audit` — run a configured DeepSeek v4.1 audit
   - `/cleaner` — cheap GLM 5.3 Flash mechanical formatting/lint/dead-code pass
   - `/model-router-check` — probe local Bridge (`:4097`), Dynamic Workflow MCP (`:4098`), LiteLLM, 9Router, and OpenCode Go

### B. One-Click VS Code Tasks

Press **`Ctrl+Shift+P` → `Tasks: Run Task`** and choose from `.vscode/tasks.json`:
- **`DeepSeek Dynamic Swarm: Multi-Agent PR Review (v4.1 Flash)`**
- **`DeepSeek Dynamic Swarm: Custom Multi-Agent Objective (v4.1 Flash)`**
- **`DeepSeek: Spotify Health Audit`** / **`Repo Health Audit`** / **`CI & Test Triage`**
- **`Cleaner: Repo Cleanup Pass (GLM 5.3 Flash)`**
- **`AI Rails: Check Bridge (4097) & Dynamic Workflow MCP (4098)`**
- **`Quality Gate: Ruff + Offline Pytest`**

### C. Direct CLI Execution (Local Bridge `127.0.0.1:4097`)

```bash
# 1. Verify local bridge & dynamic workflow MCP health
curl -sf http://127.0.0.1:4097/health
curl -sf http://127.0.0.1:4098/health

# 2. Run the 4-phase DeepSeek v4.1 Multi-Agent Dynamic Workflow on your current branch
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/deepseek_dynamic_agent.py \
  --mode pr-review --base origin/master

# 3. Run a complex multi-agent objective or multi-model consensus locally
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/deepseek_dynamic_agent.py \
  --mode multi-agent-task --objective "Design caching improvements for /api/insights"

# 4. Run any configured DeepSeek / GLM cleaner task
uv run python .github/scripts/run_deepseek_task.py --list
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/run_deepseek_task.py --task cleaner-pass

# 5. Migrate this entire AI workflow pack to another repository
uv run python .github/scripts/migrate_ai_config.py --target /path/to/other-repo --dry-run
```

### D. Triggering on GitHub PRs, Issues & Actions

- **Automatic on every PR:** `DeepSeek v4.1 Agentic Dynamic Workflow`, `OpenCode PR workflow`, `DeepSeek Harness`, `DeepSeek CR`, and `AW: DeepSeek v4.1 PR Review` run automatically.
- **PR / Issue Comments (maintainers):**
  - `/swarm review` or `/dynamic-workflow review` — run the 5-phase DeepSeek v4.1 multi-agent review (with peer dialogue) on the real PR head & update sticky comment
  - `/swarm task <objective>` or `/dynamic-workflow task <objective>` — multi-agent decomposition & peer discussion
  - `/debate <topic>` or `/swarm debate <topic>` — Architect vs Challenger vs Pragmatist adversarial debate & verdict
  - `/triage-ci [details]` — diagnose failing CI checks and propose minimal fixes
  - `/autosolve <objective>` or `/swarm fix <objective>` or `/dynamic-workflow code <objective>` — autonomous multi-agent coding & lint/test verification loop opening a draft PR
  - `/deepseek-task <task-name> [extra focus]` — run any named task from `.github/deepseek-tasks.yml`
  - `/oc analyze <focus>` or `/oc fix <task>` — OpenCode CLI variant runner
  - `@dsh` — DeepSeek Harness review/diagnose
- **Issue Labels:** Add `aw-code` (`aw-coding.md`) or `aw-orchestrate` (`aw-dynamic-orchestrator.md`) to trigger sandboxed `gh-aw` Copilot BYOK draft PRs.
- **Manual Workflow Dispatch:**
  ```bash
  gh workflow run deepseek-dynamic-workflow.yml -f mode=multi-agent-task -f objective="Audit OAuth routes"
  gh workflow run deepseek-task.yml -f task=spotify-health-audit
  ```

---

## 4. Setting Up Your Own Tasks & Workflows

1. **Add a configured DeepSeek / GLM task:** Append an entry under `tasks:` in [`.github/deepseek-tasks.yml`](.github/deepseek-tasks.yml) with `description`, `model`, `max_tokens`, `paths` (globs; secrets like `.env` and `*.key` are automatically blocked), and `prompt`. Validate with:
   ```bash
   uv run python .github/scripts/run_deepseek_task.py --task <your-task> --dry-run
   ```
2. **Add a Copilot custom agent or slash prompt:** Create `.github/agents/<name>.agent.md` or `.github/prompts/<name>.prompt.md` with YAML frontmatter (`name`, `description`, `tools`, optional `agent`/`handoffs`), then verify contracts:
   ```bash
   uv run pytest -q tests/test_github_agents_workflows.py tests/test_deepseek_task.py tests/test_deepseek_dynamic_agent.py
   ```
3. **Modify or add a `gh-aw` agentic workflow:** Edit `.github/workflows/aw-*.md` and recompile its lockfile with `gh aw compile <workflow-name>`.

---

## 5. Further Documentation

- [docs/dataset-and-operations.md](docs/dataset-and-operations.md) — Full dataset inventory, migration commands, deployment topology, and coverage details
- [docs/running-locally.md](docs/running-locally.md) — Local environment setup and migration flags
- [docs/architecture.md](docs/architecture.md) — Backend architecture, data flow, and Cloud Run Jobs
- [docs/deployment-status.md](docs/deployment-status.md) — Live deployment notes and Spotify broker wiring
- [AGENTS.md](AGENTS.md) — Enforced coding conventions, testing patterns, and workflows
