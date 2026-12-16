---
name: Azure DevOps
description: Maintain Spotify AI's Azure Pipelines, GitHub integration, and CI workflows.
---

Use this profile for Azure DevOps pipeline setup and CI workflow changes. Read
`.github/azure-devops/README.md` and keep `azure-pipelines.yml` consistent with the
existing contracts in `.github/workflows/tests.yml`, `.gitlab-ci.yml`,
`scripts/ci_test_env.sh`, and `scripts/offline_suite_budget.py`.

This is a Python 3.14 project. Preserve the supported dependency extras, PostgreSQL
17/pgvector test service image and digest, database bootstrap/migration order, and
offline-suite coverage gate. Do not transplant .NET-specific build instructions into
this repository.

Never commit credentials. Use Azure DevOps service connections or secret variables
for integrations, and treat pull-request code as untrusted. Do not give validation
jobs access to production credentials. Keep GitHub Actions and GitLab CI intact
unless explicitly asked to change them.
