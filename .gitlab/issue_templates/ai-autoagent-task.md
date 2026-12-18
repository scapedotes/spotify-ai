## 🤖 AutoAgent / GitLab Duo + @deepseek Task

> Use **GitLab Duo Chat** (configured via `.gitlab/duo/chat-rules.md` + `.gitlab/duo/mcp.json`) or the **Replica VPS** workspace (`https://vscode.domenode.cloud`) to run this task end-to-end.

### Execution Mode
<!-- Check one -->
- [ ] `/autoagent` — Full 5-phase Plan → Cross-Vendor Peer Debate → Code → Ruff/Pytest → MR
- [ ] `/automated` — Automated CI/pipeline/MR diagnosis, repair & verification
- [ ] `@deepseek` — Fast direct Q&A, diagnosis, or targeted patch suggestion
- [ ] `/swarm` — Parallel multi-model review / audit via Replica VPS Dynamic Workflow MCP
- [ ] `/debate` — Cross-vendor design debate (GitLab Duo vs DeepSeek v4.1 vs GLM 5.3)

### Objective & Acceptance Criteria

<!-- Describe the goal, bug, or feature clearly -->

### Target Files / Scope (optional)

<!-- Example: src/spotify_ai/api/, tests/test_chat.py -->

### Verification Gates
- [ ] `uv run ruff format --check && uv run ruff check`
- [ ] `uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke`
- [ ] `uv run python scripts/ci_gate_contract.py`
