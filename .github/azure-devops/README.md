# Azure DevOps

`azure-pipelines.yml` runs the Spotify AI CI checks on pushes and pull requests. It
uses Microsoft's hosted Ubuntu 24.04 agent, Python 3.14, and a PostgreSQL 17/pgvector
service. No self-hosted runner or committed credentials are required.

1. In Azure DevOps, create a pipeline connected to this GitHub repository and select
   `azure-pipelines.yml`.
2. Authorize the GitHub service connection and pipeline permissions in Azure DevOps.
   Store any integration credentials in a service connection or secret variable, not
   in the repository.
3. After the first successful run, optionally require the Azure Pipelines status check
   in the GitHub `master` branch ruleset.

The pipeline runs Ruff formatting and lint checks plus the offline test suite with its
PostgreSQL schema setup, 5-minute budget, and 65% coverage floor. GitHub Actions remains
in place for the existing e2e and image-hygiene checks.

Select **Azure DevOps** in Copilot's agent picker for repo-aware help maintaining this
integration. The profile guides code changes; Azure-side pipeline and service
connection authorization must still be configured in Azure DevOps.
