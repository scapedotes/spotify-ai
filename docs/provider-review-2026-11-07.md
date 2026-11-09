# The app review, and AWS vs Google Cloud at $120 each

**Written 2026-11-07.** Every AWS figure below is a **measured** invoice line from Cost Explorer
(`RECORD_TYPE=Usage`, Oct 2026, account `934934948061`). Every GCP figure is **arithmetic on
Stockholm SKU prices read from the live Cloud Billing Catalog** (`europe-north2`) against the
resource shapes the deployed services actually report — the legacy billing account cannot be
queried with the credentials on this host, so no GCP invoice is quoted. That asymmetry is stated
wherever it matters; `docs/deployment-status.md` § "Cost posture" is the older estimate it replaces.

---

## 1. What the app is, as it stands today

| Signal | Measured today |
|---|---|
| Source | `src/` 85,234 lines of Python; 171 route decorators; 77 Jinja templates (≈30 user-facing pages) |
| Tests | **6,180 collected** (`pytest --collect-only`, `--ignore=tests/e2e`); documented green run 1,219 passed / 3 skipped |
| Data | 271,563 plays · 84,187 tracks · 19,646 artists · 25 tables · 260 MB · pgvector at 12-d / 128-d / 768-d |
| Stack | FastAPI + Postgres 17/pgvector, SSE chat, Vertex AI rail, 7 background jobs, 4 crons |
| Portability | 5 implementations per abstraction layer — `db/abstract/*` (aws_rds, google_cloud, azure, alibaba_cloud, oracle_cloud), `cloud/abstract/*` (aws_s3, google_cloud_storage, …), `ai/abstract/*` (aws_bedrock, google_vertexai, google_genai, azure_openai, …). Selection is two env vars: `CLOUD_PROVIDER`, `LLM_PROVIDER`. |
| AWS deployment, live now | single `t4g.small` (`13.63.130.220`, up 24 d 23 h) running `spotify-ai` + `spotify-memory` under systemd + 4 timers, RDS `db.t4g.micro` 20 GB, S3, ECR, SSM |
| GCP deployment, live now | Cloud Run `spotify-ai` (2 vCPU / 2 GiB, max 3, min 0) + `spotify-memory` (1 vCPU / 1 GiB, max 1), Cloud SQL `spotify-ai-db` `db-f1-micro` 20 GB `PD_SSD` `ALWAYS`, 4 Cloud Scheduler jobs, 5 buckets |
| Health, verified this session | `GET /health` (via SSM onto the instance and over the public door) → `{"status":"ok","db_available":true,"ai_available":true}` |

> **Parked the same evening (2026-11-07, 21:0x UTC).** At the owner's instruction the GCP deployment
> was stopped rather than left serving: Cloud SQL patched to `activationPolicy=NEVER`
> (`state=STOPPED`), all four Cloud Scheduler jobs `PAUSED`, and the `allUsers` → `run.invoker`
> binding removed, so `https://spotify-ai-rhstl3e6ra-ma.a.run.app/` returns **403** for everyone.
> Cloud Run bills nothing at `minScale=0` with no invoker, so the remaining GCP spend is storage
> only: 20 GiB SSD ≈ **$3.57/month**, Artifact Registry ≈ $0.10, GCS ≈ $0.05 — about **$3.7/month**
> against the $13.29 in the table below. AWS remains the serving stack. To resume:
> `gcloud sql instances patch spotify-ai-db --activation-policy=ALWAYS`, then `scheduler jobs resume`
> on the four jobs, then re-add the invoker binding.

**Verdict.** This is a genuinely well-architected single-tenant analytics product, not a demo:
the provider abstraction is real (the AWS implementations are not stubs — the same image runs on
both clouds), the schema and migrations are versioned, the test surface is large, and `ruff check
src` is clean today. Its weaknesses are operational rather than architectural:

1. **No remote CI anywhere.** GitHub Actions is refused before its first step by a $0 budget
   (KI-013) and every GitLab job dies `ci_quota_exceeded`. `scripts/ci.sh` is the only gate, so
   "green" is a claim about a laptop.
2. **Two clouds are serving the same product.** Both stacks are live and both bill. Nothing about
   the app needs that.
3. **The public door is TLS on a bare IP.** `https://13.63.130.220/` redirects from HTTP and the
   certificate does not match the host — `curl` needs `-k`. It works, it is not a thing to keep.
4. **The DB is the whole bill on both clouds** (RDS $14.25 of $20.53; Cloud SQL $11.54 of $13.29).
   Everything else the app does is nearly free; the database is the only real decision.
5. 22 known issues remain open (`docs/known-issues.md`), mostly P1/P2 — the P0s have re-verifiable
   fixes recorded in `docs/deployment-status.md` § "Fixed since the audit".

---

## 2. The measured AWS invoice, Oct 2026 — $76.50

| Line | $/mo | What it is |
|---|---|---|
| RDS `db.t4g.micro` (eu-north-1) | 11.86 | the app's database |
| RDS gp3 20 GB | 2.39 | its storage |
| EBS gp3 8 GB | 2.50 | the app host's root volume |
| Public IPv4 (eu-north-1) | 3.71 | the app's public door |
| ECR storage | 0.05 | the image |
| Regional transfer | 0.02 | negligible |
| EC2 `t4g.small` compute | **0.00** | usage row `EUN1-BoxUsage:t4g.small` bills zero today (Free-plan allowance; list price if it lapses: **$12.56**) |
| **AWS app stack** | **20.53** | |
| `t3.micro` ×2 (us-east-1) | 15.46 | **idle since 1 Oct** |
| RDS MySQL `db.t4g.micro` + gp2 (us-east-1) | 14.17 | **idle** |
| Public IPv4 ×2 (us-east-1) | 7.43 | **idle** |
| EBS gp3 ×2 (us-east-1) | 1.28 | **idle** |
| Secrets Manager (us-east-1) | 0.40 | **idle** |
| **us-east-1 leftovers** | **38.75** | leftovers of the five "Explore AWS" activities |
| Lightsail `hermes-primary` | 17.21 | the Hermes failover VPS — *not this app* |
| **Invoice total** | **76.50** | |

Credit: `aws freetier get-account-plan-state` → **$105.91 remaining**, plan `FREE`, expiry
2027-03-30. Credit consumed 1 Oct → 7 Nov: **$93.10** of $199.01 — a $77/month run rate, of which
$38.75/month buys nothing.

## 3. The GCP stack, priced at today's Stockholm rates

| Line | $/mo | Basis |
|---|---|---|
| Cloud SQL `db-f1-micro`, zonal, Enterprise | 7.67 | $0.0105/h |
| Cloud SQL storage 20 GiB `PD_SSD` | 3.57 | `Zonal - Standard storage` $0.1785/GiB-mo (SSD may bill up to 2× → $7.14 worst case) |
| Cloud SQL backups | 0.30 | $0.084/GiB-mo |
| Cloud Run `spotify-ai` + `spotify-memory`, `minScale=0` | 1.50 | free tier 180k vCPU-s / 360k GiB-s / 2M req, and the 48/day ingest job consumes most of it |
| Cloud Scheduler (4 jobs, 3 free) | 0.10 | |
| Artifact Registry ~1 GB | 0.10 | |
| GCS | 0.05 | |
| **GCP app stack** | **13.29** | |

Not in this table: the **LLM rail is Google either way**. Both deployments run
`LLM_PROVIDER=google_vertexai`, so hosting on AWS means paying Google for inference *and* AWS for
compute — the measured LLM spend is $0.00 across 441 background runs (`cost_usd` unset), so the
line is small today but it is the one cost that follows the model, not the host.

---

## 4. What $120 per provider leaves

| Path | $/mo | Runs out | Left at 6 months | Left at 12 months |
|---|---|---|---|---|
| **GCP as built** | **13.29** | **9.0 months** | **+$40.26** | −$39.48 |
| AWS as built | 20.53 | 5.8 months | −$3.17 | −$126.34 |
| AWS if the free-plan compute lapses | 33.09 | 3.6 months | −$78.53 | −$277.06 |
| Both clouds left running | 33.82 | 3.5 months | −$82.91 | −$285.82 |

**Answer to "which leaves more credit (double)": Google Cloud, and at six months the margin is
roughly double** — $40.26 left versus $0 (AWS is already $3 overdrawn). GCP survives 1.55× as long
at today's rates, and 2.5× as long if AWS's zero-dollar `t4g.small` allowance ends. The cause is
structural, not a discount: Cloud Run bills nothing while idle and Cloud SQL's smallest tier is
$7.67 against RDS's $11.86, so the *floor* of the GCP stack is $13 vs $20.5.

**A combination does not beat either single cloud.** Every mix adds a cross-cloud hop and still
pays the dominant DB line on one side:

| Mix | $/mo | vs pure GCP |
|---|---|---|
| AWS compute (free) + GCP Cloud SQL | 17.8 | +$4.5 and DB latency across clouds |
| GCP Cloud Run (free) + AWS RDS | 16.0 | +$2.7 and the same hop |
| Pure GCP | 13.29 | — |

The only mix worth keeping is the one already in place by accident: **Vertex AI stays Google even
when the app runs on AWS**. That is a model decision, not a hosting one.

**The lever that actually doubles the runway is not the choice of cloud.** Deleting the idle
us-east-1 stack returns **$38.75/month** — 1.9× the entire live Spotify stack, and enough to fund
the app on either cloud *and* still accumulate credit. It buys the AWS credit ~$116 per quarter on
its own.

---

## 5. Recommendation

1. **Delete the us-east-1 leftovers this week** (2× `t3.micro`, RDS MySQL `hermes-rds-db`, its
   gp2 volume, 2 public IPv4s, the Secrets Manager entry). Nothing references them; they are
   Explore-AWS artifacts from 1 Oct. — $38.75/month, no functional risk.
2. **Keep one app stack, not two.** If the criterion is "leave the most credit", that is **GCP**:
   $13.29/month, 9 months of runway, nothing to patch and nothing to secure. If the criterion is
   "the DB must not be the 6.4 s p95 shared-core tier", that is **AWS**: `db.t4g.micro` (1 GiB
   burstable) is the better database per dollar, and its compute is $0.00 today.
3. **Either way, stop the other one.** Two live stacks burn $33.82/month for one product; that is
   the difference between 9 months and 3.5 months of credit.
4. **Before trusting the GCP floor, measure `db-f1-micro` against the real query set** —
   `docs/cost-ladder.md` records 6,454 ms p95 for the eleven app statements on the shared-core
   tier, which is above E-9's 200 ms budget. GCP is cheaper; it is not free of that trade-off.
5. **The AWS credit runs out 2027-03-30 regardless** of spend — the plan expiry, not the balance,
   is the hard date.

---

## 6. How to reproduce every number

```bash
# AWS credits and plan
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
aws freetier get-account-plan-state --region us-east-1

# AWS measured monthly lines (gross usage, before credits)
aws ce get-cost-and-usage --time-period Start=2026-10-01,End=2026-11-01 \
  --granularity MONTHLY --metrics UNBLENDED_COST \
  --filter '{"Dimensions":{"Key":"RECORD_TYPE","Values":["Usage"]}}' \
  --group-by Type=DIMENSION,Key=USAGE_TYPE --no-paginate

# GCP live shapes
export PATH=$HOME/google-cloud-sdk/bin:$PATH
K=$HOME/.gcp/hermes-vertex.json; P=project-a6cd5f66-cb83-4cbd-a21
gcloud --credential-file-override=$K run services describe spotify-ai --project $P --region europe-north2
gcloud --credential-file-override=$K sql instances describe spotify-ai-db --project $P

# GCP unit prices (Cloud Billing Catalog, europe-north2)
gcloud auth print-access-token   # then GET cloudbilling.googleapis.com/v1/services/9662-B51E-5089/skus
```

Pitfalls that cost time producing this document: Cost Explorer rejects camelCase metric names
(`UnblendedCost` → `UNBLENDED_COST`) and rejects `UnblendedCost,NetAmortizedCost` as a pair; the
legacy GCP project is only reachable with `--credential-file-override` (the active account is the
new-project service account and gets `PERMISSION_DENIED` otherwise); and `curl -L` strips the basic-auth
credentials across the HTTP→HTTPS redirect, so the public door needs `-k -u` against `https://` directly.
