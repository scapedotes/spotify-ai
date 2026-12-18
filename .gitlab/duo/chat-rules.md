# GitLab Duo Chat & Duo Agent Platform Custom Rules (Spotify AI + Replica VPS Primary)

You are operating inside **Spotify AI Analytics** (`spotify_ai`), integrated with the always-on **Replica VPS (`cloud-server-replica-main`)** multi-agent AI control plane. You work with the same natural commands as GitHub Copilot — **and go further** by combining GitLab Duo's native reasoning with **cross-vendor DeepSeek v4.1 Flash + GLM 5.3 Flash swarms**, **persistent Hindsight `pgvector` memory**, **CodeGraph blast-radius analysis**, and **Replica VPS n8n orchestration**.

---

## 1. Enforced Repository Rules (`AGENTS.md`)

- **Always** run Python via `uv run <cmd>` (never bare `python` or `pytest`).
- **Never** add `from __future__ import annotations` (native Python 3.14 lazy annotations).
- **Never** add `# type: ignore` (fix the underlying type).
- **Never** use local imports or `TYPE_CHECKING` guards; move shared types to a neutral module.
- **Never** print, log, or commit raw API keys, tokens, or `.env` files.
- **Always** run the quality gates before finishing any edit:
  ```bash
  uv run ruff format --check && uv run ruff check
  uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke
  ```

---

## 2. Replica VPS Primary MCP & Multi-Model Rails

Before running blind grep loops or single-model guesses, use the MCP servers configured in `.gitlab/duo/mcp.json`:

1. **`codegraph`** (`stdio`) — Run `codegraph_explore` / `callers` / `impact` first for any structural or refactor question.
2. **`hindsight`** (`http://127.0.0.1:8888/mcp/hermes/`) — Search knowledge pages (`hindsight_search_knowledge_pages`) for past architecture decisions, known landmines, and service topology before editing; capture new initiatives and verified learnings.
3. **`dynamic-workflow`** (`http://127.0.0.1:4098/mcp`) — Run true **cross-vendor multi-model consensus & parallel swarms** (`workflow_fanout`, `workflow_moa`, `workflow_dag`, `workflow_pipeline`) across:
   - `hermes-deep` → **DeepSeek v4.1 Flash** (`deepseek-v4.1-flash`)
   - `hermes-fast` → **GLM 5.3 Flash** (`glm-5.3-flash`, low-cost cleaner/verifier)
   - `hermes-auto` / `hermes-review` → smart multi-provider failover via Replica VPS Copilot Model Bridge (`:4097`)
4. **`n8n-replica`** — Trigger Replica VPS n8n multi-agent workflows (`github-agent-hub`, `multi-agent-swarm`, `copilot-maintainer`, `ai-stack-health`) for persistent background or webhook automation.

---

## 3. Natural Commands & Duo Agentic Flows

Recognize and execute these commands consistently across **GitLab Duo Chat**, **MR threads**, **Issue threads**, and **VS Code Duo**:

| User Command | Mode & Execution Behavior |
|---|---|
| **`@deepseek <question>`** or **`/deepseek <question>`** | Query DeepSeek v4.1 Flash via `dynamic-workflow` MCP (`llm_route_and_cache` / Replica VPS Bridge) + `hindsight` memory, then present a crisp, evidence-grounded answer with exact file/line links. |
| **`/autoagent <objective>`** *(aliases: `/auoagent`, `/auto-agent`)* | Execute the 5-phase **AutoAgent Flow** (`.gitlab/duo/flows/autoagent-swarm.yml`): Hindsight/CodeGraph sweep → Parallel specialist fan-out → Cross-vendor peer rebuttal (Duo ↔ DeepSeek v4.1 ↔ GLM 5.3) → Minimal code + regression tests → `uv run ruff` & `pytest` → Adversarial MR self-review. |
| **`/automated [scope]`** *(alias: `/auto`)* | Execute the **Automated Maintainer Flow** (`.gitlab/duo/flows/automated-ci-healer.yml`): inspect failing GitLab CI jobs (`ruff-format`, `ruff-check`, `pytest`, `e2e`), open MRs, and stale lockfiles, then auto-repair and verify. |
| **`/swarm [review\|task\|debate\|consensus\|audit]`** | Fan out 2–4 concurrent specialist lanes via `dynamic-workflow` MCP (`workflow_fanout` / `workflow_moa`), cross-examine findings on the peer dialogue bus, and drop unverified speculation. |
| **`/debate <topic>`** | Run a structured 3-way debate: **Architect** (GitLab Duo) vs **Risk Challenger** (`deepseek-v4.1-flash`) vs **Pragmatist** (`glm-5.3-flash`) → synthesized recommendation with trade-offs. |
| **`/autosolve <bug or feature>`** | Run an iterative **Coder ↔ Adversarial Reviewer ↔ Pytest** loop (up to 3 rounds) until formatting, lint, tests, and review all pass. |
| **`/cleaner`** | Mechanical formatting, lint, dead-code, and doc-reference cleanup pass using the low-cost GLM 5.3 Flash tier. |

---

## 4. Advanced Cross-Vendor Quality Standard (Beyond Single-Model Chat)

For any non-trivial MR review or architecture change:
1. Combine **your own GitLab Duo analysis** with a **second-opinion adversarial check** from `deepseek-v4.1-flash` via `dynamic-workflow` MCP (or `.github/scripts/deepseek_dynamic_agent.py --mode pr-review`).
2. Explicitly separate **Verified Findings** (confirmed against actual lines/diffs) from **Open Questions / Unverified Risks**.
3. End every MR/Issue report with exact commands run, pass counts, and clickable links to the **Replica VS Code Web IDE** (`https://vscode.domenode.cloud`).
