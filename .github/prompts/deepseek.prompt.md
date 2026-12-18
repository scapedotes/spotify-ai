---
name: deepseek
description: "Fast direct @deepseek v4.1 Flash Q&A, code explanation, diff critique, or quick fix proposal via Replica VPS Model Bridge."
argument-hint: "<question, file path, error log, or quick coding request>"
agent: deepseek
tools:
  - search
  - codebase
  - problems
  - usages
  - changes
  - githubRepo
  - dynamic-workflow/*
  - codegraph/*
  - hindsight/*
---

# `/deepseek` — Direct DeepSeek v4.1 Flash Assistant (Replica VPS Primary)

Answer the user's question or inspect the referenced code directly using **DeepSeek v4.1 Flash** (`deepseek-v4.1-flash`) backed by the Replica VPS Model Bridge (`:4097`) and Hindsight Memory (`:8888`).

1. Inspect the exact files or git diff referenced (never guess file paths or line numbers).
2. Answer directly in concise GitHub Markdown with concrete file links, root cause, and minimal patch or command.
3. If the task turns out to need multi-file implementation and tests, offer a one-click handoff to `/autoagent` (`swarm-coordinator`) or `auto-coder`.
