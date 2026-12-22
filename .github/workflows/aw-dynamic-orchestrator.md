---
name: "AW: DeepSeek v4.1 Dynamic Multi-Agent Orchestrator"
description: "GitHub Agentic Workflow (Copilot BYOK -> OpenCode Go DeepSeek v4.1 Flash) importing workflow-orchestrator for multi-step planning, review, and autonomous draft PR delivery."
on:
  workflow_dispatch:
    inputs:
      objective:
        description: "Complex multi-step engineering objective (review, audit, or implement in draft PR)"
        required: true
        type: string
      mode:
        description: "Execution mode: review-only or implement-pr"
        required: false
        default: implement-pr
        type: choice
        options:
          - implement-pr
          - review-only
  issues:
    types: [labeled]
if: github.event_name == 'workflow_dispatch' || github.event.label.name == 'aw-orchestrate'
concurrency:
  job-discriminator: "${{ github.run_id }}"
env:
  AWF_HOST_HOME: /tmp/gh-aw/home
  HOME: /tmp/gh-aw/home
permissions:
  contents: read
  issues: read
  pull-requests: read
  copilot-requests: none
runs-on: [self-hosted, docker]
runs-on-slim: [self-hosted, docker]
engine:
  id: copilot
  bare: true
  model-catalog: false
  env:
    COPILOT_PROVIDER_TYPE: "openai"
    COPILOT_PROVIDER_BASE_URL: "http://host.docker.internal/v1"
    COPILOT_PROVIDER_API_KEY: "opencode-go-local-proxy"
    COPILOT_MODEL: "deepseek-v4.1-flash"
imports:
  - .github/agents/workflow-orchestrator.agent.md
timeout-minutes: 25
tools:
  github:
    toolsets: [repos, issues, pull_requests]
  edit:
  bash:
    - "*"
steps:
  - name: Start OpenCode Go BYOK proxy (port 80)
    env:
      OPENCODE_API_KEY: ${{ secrets.OPENCODE_API_KEY }}
      OPENCODE_GO_MODEL: "deepseek-v4.1-flash"
      OPENCODE_SESSION_ID: "ses_ghaw_${{ github.run_id }}"
      OPENCODE_PROXY_HOST: "0.0.0.0"
      OPENCODE_PROXY_PORT: "80"
    run: |
      mkdir -p /tmp/gh-aw
      sudo env OPENCODE_API_KEY="$OPENCODE_API_KEY" OPENCODE_GO_MODEL="$OPENCODE_GO_MODEL" OPENCODE_SESSION_ID="$OPENCODE_SESSION_ID" OPENCODE_PROXY_HOST="$OPENCODE_PROXY_HOST" OPENCODE_PROXY_PORT="$OPENCODE_PROXY_PORT" nohup python3 .github/scripts/opencode_go_proxy.py > /tmp/gh-aw/opencode-go-proxy.log 2>&1 < /dev/null &
      for _ in $(seq 1 20); do
        if curl -sf http://127.0.0.1:80/health > /dev/null 2>&1; then
          echo "OpenCode Go proxy is ready on port 80"
          exit 0
        fi
        sleep 1
      done
      echo "::error::OpenCode Go proxy failed to start"
      cat /tmp/gh-aw/opencode-go-proxy.log || true
      exit 1
network:
  allowed:
    - defaults
    - host.docker.internal
safe-outputs:
  threat-detection:
    runs-on: [self-hosted, docker]
  create-pull-request:
    title-prefix: "[AW Dynamic] "
    labels: [automation, dynamic-workflow]
    draft: true
    max: 1
  add-comment:
    target: "*"
    max: 2
  create-issue:
    title-prefix: "[AW Dynamic] "
    labels: [automation, dynamic-workflow]
    max: 1
sandbox:
  agent:
    id: awf
---

# Dynamic Multi-Agent Orchestrator (DeepSeek v4.1 Flash via Copilot BYOK)

Follow your imported `workflow-orchestrator` custom agent instructions to execute complex multi-step work on `${{ github.repository }}`.

- **Objective:** `${{ inputs.objective || github.event.issue.title }}`
- **Mode:** `${{ inputs.mode || 'implement-pr' }}`

## Execution Phases

1. **Sweep:** Inspect `AGENTS.md`, relevant source files, tests, and recent git history.
2. **Plan:** Break the objective into atomic slices (architecture, implementation, security review, tests).
3. **Execute:**
   - If `mode == review-only`, inspect without modifying files and publish a structured report via `add_comment` or `create_issue`.
   - Otherwise, implement minimal, well-tested changes, run local verification (`uv run ruff` / `uv run pytest` when available), self-review adversarially, and open one draft PR via `create_pull_request`.
4. **Footer:** End every output with `> Powered by OpenCode Go deepseek-v4.1-flash via gh-aw Copilot BYOK Dynamic Orchestrator`.
