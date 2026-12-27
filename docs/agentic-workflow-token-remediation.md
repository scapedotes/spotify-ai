# Agentic workflow GitHub token remediation

Issue #16 tracks an `oauth_token_check_failed` failure from the `aw-review`
workflow. The workflow itself is compiled correctly: its activation job runs
`check_oauth_tokens.sh`, which rejects any of these repository secrets when its
value begins with the OAuth user-token prefix `gho_`:

- `COPILOT_GITHUB_TOKEN`
- `GH_AW_GITHUB_TOKEN`
- `GH_AW_GITHUB_MCP_SERVER_TOKEN`

The values live in GitHub Actions repository secrets, not in this repository, so
no source change can rotate them. This repository owns the guardrails and the
operator runbook below.

## What the repository enforces

- `tests/test_github_agents_workflows.py` verifies every `aw-*.lock.yml` keeps the
  `check-oauth-tokens` step wired to the `oauth_token_check_failed` activation
  output, and that `aw-*.md` sources do not override those compiler-managed token
  checks.
- The workflow and agent-configuration secret scanners, including the PRISM guard
  in `.agents/plugins/spotrecap-mesh/hooks/prism_guard.py`, reject GitHub OAuth
  tokens (`gho_...`) as well as classic (`ghp_...`) and fine-grained
  (`github_pat_...`) tokens.

## Operator remediation

Run these read-only checks from a maintainer account with repository admin or
Actions-secret read access. They show metadata and names only, never values:

```bash
gh secret list --repo spotrecaps/spotify-ai
gh aw doctor --repo spotrecaps/spotify-ai --dir .
```

`gh aw doctor` cannot read secret values or prove their token type; use it for
metadata and freshness checks only.

If any of the three secrets above holds an OAuth token, replace it in a secure
terminal prompt (do not pass the token with `--value`, and never paste it into an
issue, pull request, or shell command line):

```bash
gh aw secrets set GH_AW_GITHUB_TOKEN --repo spotrecaps/spotify-ai
gh aw secrets set GH_AW_GITHUB_MCP_SERVER_TOKEN --repo spotrecaps/spotify-ai
gh aw secrets set COPILOT_GITHUB_TOKEN --repo spotrecaps/spotify-ai
```

Create each replacement as a **fine-grained personal access token** scoped to the
minimum repositories and permissions the workflows need. The `aw-review` workflow
uses Copilot BYOK through the local OpenCode Go proxy, so it does not use
`COPILOT_GITHUB_TOKEN` for inference; if no other workflow needs that secret,
delete it instead of replacing it:

```bash
gh secret delete COPILOT_GITHUB_TOKEN --repo spotrecaps/spotify-ai
```

`GH_AW_GITHUB_TOKEN` is likewise an optional override over the default
`GITHUB_TOKEN`; keep it only when the safe outputs need permissions or repository
scope the workflow's `GITHUB_TOKEN` does not have.

## Verification

After the operator updates the secrets:

1. Dispatch or re-run `aw-review` on a recent pull request.
2. Open the run's `activation` job and confirm **Check for OAuth tokens** succeeds
   and `oauth_token_check_failed` is not `true`.
3. Confirm no new recurrence comment is added to issue #16 by the failure reporter.
4. Close issue #16 once a fresh run reaches the agent job.
