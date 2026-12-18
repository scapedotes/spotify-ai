---
name: cleaner
description: "Dispatch a cheap small-model cleanup pass (GLM 5.3 Flash via the local OpenCode Go bridge) for formatting, lint, dead-code, and doc tidy-ups."
argument-hint: "[optional file paths or cleanup focus]"
agent: cleaner
tools: ['read', 'search', 'edit', 'terminal']
---
# Cleaner Dispatch
1. Validate the configured task payload without spending tokens:
   ```bash
   uv run python .github/scripts/run_deepseek_task.py --list
   uv run python .github/scripts/run_deepseek_task.py --task cleaner-pass --dry-run
   ```
2. Run the small-model cleanup pass through the local BYOK bridge:
   ```bash
   DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
     uv run python .github/scripts/run_deepseek_task.py --task cleaner-pass
   ```
3. Apply only mechanical, low-risk fixes, then verify:
   ```bash
   uv run ruff format && uv run ruff check --fix
   uv run pytest -q --tb=short <affected-tests>
   ```
4. Escalate anything requiring design judgement to `hermes-bridge` /
   `opencode-go/deepseek-v4.1-flash`.
