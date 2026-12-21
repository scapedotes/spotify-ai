---
name: n8n-workflow
mode: agent
agent: n8n-orchestrator
description: Inspect, trigger, sync, or expand n8n workflows across cloudy (new-vps) and onecom-vps, keeping config/n8n/workflows/ in sync.
---

Inspect the current n8n workflow blueprints in `config/n8n/workflows/`, verify live health on both `cloudy` and `onecom-vps` (`/webhook/ai-stack-health` and `/webhook/fleet-status`), and execute the requested n8n automation task.

Requirements:
- Never hardcode API keys, bearer tokens, or webhook secrets inside git-tracked JSON files.
- Route LLM calls inside n8n workflows through `http://host.docker.internal:4097/smart/v1/chat/completions` (`hermes-auto`) so rate limits on any single upstream provider never break automations.
- Validate any updated blueprint JSON with `uv run pytest -v tests/test_n8n_and_github_layout.py` before finishing.
