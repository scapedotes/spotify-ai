# Gemini code review rail (GitHub → Vertex AI)

Gemini reviews pull requests and answers `@gemini-cli` mentions on this repo.
All model traffic goes to **Vertex AI** in Google Cloud project `spotify-enterprise`
(owner: pnbworkmail@gmail.com), never to a public API key.

## Components

| Piece | Value |
| --- | --- |
| Google Cloud project | `spotify-enterprise` (number `112387115974`) |
| Billing account | `01DE39-4EE482-6DD8D3` ("My Billing Account", open) |
| Service account | `gemini-ci@spotify-enterprise.iam.gserviceaccount.com` |
| SA roles | `roles/aiplatform.user`, `roles/cloudaicompanion.user` |
| GitHub secret | `GEMINI_SA_KEY` (JSON key of the SA above) |
| Repo variables | `GOOGLE_CLOUD_PROJECT=spotify-enterprise`, `GOOGLE_CLOUD_LOCATION=global`, `GEMINI_MODEL=gemini-3.8-flash`, `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_GENAI_USE_GCA=false` |
| Workflows | `.github/workflows/gemini-{dispatch,review,invoke,triage,plan-execute}.yml` |
| Review rules | `GEMINI.md` + `.gemini/styleguide.md` |

## Auth: service-account key, not WIF

The original rail used keyless Workload Identity Federation. WIF **cannot** be
created in the organisation that owns `spotify-enterprise`
(`iam.workloadIdentityPools.create` returns 403 even for project Owner, so an
organisation-level restriction is in force). The workflows therefore mint ADC
from `secrets.GEMINI_SA_KEY`:

```yaml
- uses: 'google-github-actions/auth@v2'
  with:
    credentials_json: '${{ secrets.GEMINI_SA_KEY }}'
```

`run-gemini-cli` must run **without** `gcp_service_account` /
`gcp_workload_identity_provider` inputs, otherwise it attempts its own WIF
exchange and fails. `gcp_project_id` and `gcp_location` are still passed so the
CLI sets `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION`.

## Operating it

- Review every new PR automatically: open the PR (dispatch fires on `opened`).
- Re-review on demand: comment `@gemini-cli /review` (OWNER/MEMBER/COLLABORATOR only).
- Ask for work: `@gemini-cli <instruction>` inside an issue or PR comment.

## How a review runs

1. `Collect the pull request diff` checks out the PR head and writes `pr.diff`
   (`gh pr diff`) plus `pr.json` (`gh pr view --json`) **into the workspace** —
   Gemini CLI refuses to read files outside it.
2. `run-gemini-cli` reads those two files with `read_file` only (12 turns, no
   shell) and returns the review as its final response.
3. `Post the review` sends `steps.gemini_pr_review.outputs.summary` through
   `gh pr review --comment --body-file`.

Posting never depends on the model's tool use, so a chatty model cannot hang the
job or forget to comment.

## Rotating the key

```bash
gcloud iam service-accounts keys create ~/.gcp/spotify-enterprise.json \
  --iam-account=gemini-ci@spotify-enterprise.iam.gserviceaccount.com \
  --project=spotify-enterprise
gh secret set GEMINI_SA_KEY --repo devcloner/my-spotify-app < ~/.gcp/spotify-enterprise.json
gcloud iam service-accounts keys delete <OLD_KEY_ID> \
  --iam-account=gemini-ci@spotify-enterprise.iam.gserviceaccount.com --project=spotify-enterprise
```

## Why the project had to move

`spotify-enterprise` was originally billed to `01C4AA-F0AA64-279BD6`, whose
outstanding balance made every Vertex call fail with
`403 PERMISSION_DENIED ... issues with your billing account`. It is now linked to
the open billing account above; a live `generateContent` call against
`gemini-3.8-flash`, `gemini-3.7-flash` and `gemini-4-argon` returns 200.
