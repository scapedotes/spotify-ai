---
name: deepseek-task
description: Execute or customize a configured DeepSeek v4.1 Flash task on the Spotify AI repository via .github/deepseek-tasks.yml.
argument-hint: "Task name (spotify-health-audit | repo-health-audit | analytics-query-review | ui-chat-review | ci-test-triage | docs-consistency | cleaner-pass | custom) and optional focus"
agent: hermes-bridge
tools: ['read', 'search', 'terminal']
---

# Configured DeepSeek Task Actor

Run a configured DeepSeek task defined in `#file:.github/deepseek-tasks.yml` using `#file:.github/scripts/run_deepseek_task.py`.

## Workflow
1. List available configured tasks if none was specified:
   ```bash
   uv run python .github/scripts/run_deepseek_task.py --list
   ```
2. Validate context assembly first with `--dry-run`:
   ```bash
   uv run python .github/scripts/run_deepseek_task.py --task <task-name> --dry-run
   ```
3. Execute against the local OpenCode Go / Copilot model bridge (`http://127.0.0.1:4097/opencode/v1`) or GitHub Actions workflow (`gh workflow run deepseek-task.yml -f task=<task-name>`):
   ```bash
   DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
     uv run python .github/scripts/run_deepseek_task.py --task <task-name>
   ```
4. Verify every finding directly against the source files before applying any edits, then run `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short`.
