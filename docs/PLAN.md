# AWS Cloud Lab: Duely

A hands-on lab for learning AWS end to end, built around a real application.
**The application code is already written** (in `app/`). **Your job is the
infrastructure**, starting from the code build: registry, pipelines, network,
identity, platform, data, AI, security and operations. Everything is built with
**test and destroy**: bring it up, learn, tear it down.

| Who | Owns |
|---|---|
| Claude (generated) | `app/backend`, `app/web`, `docker-compose.yml`. Ask for changes when infra needs them. |
| You | `infra/`, `.github/workflows/`, `deploy/` (Helm), runner images, everything in the cloud |

This repo stays strictly on AWS. No resources from other clouds.

---

## 1. The application: Duely, a deadline radar for everyday paperwork

People lose money to auto-renewals, missed cancellation windows and expired
warranties because the deadlines are buried in documents. Duely takes a lease,
insurance policy, warranty, subscription, bill or government notice and:

1. stores it (S3, KMS-encrypted)
2. reads it (Textract)
3. extracts obligations with an LLM (Bedrock): due dates, cancellation windows, amounts, what to do
4. shows a dashboard of upcoming deadlines and costs (Aurora PostgreSQL, ElastiCache)
5. sends reminders before each deadline (scheduled job → SNS)
6. records an activity log (DynamoDB)

### Components (2 images)

| Image | Role | Command | Port |
|---|---|---|---|
| `duely-backend` | API | default (`uvicorn app.main:app`) | 8080 |
| `duely-backend` | Worker (SQS consumer) | `python -m app.worker` | metrics on 9100 |
| `duely-backend` | Reminder job (CronJob) | `python -m app.jobs reminders` | – |
| `duely-web` | SPA on nginx (proxies `/api` to the backend) | default | 8080 |

Run it locally first so you know what "working" looks like:
`docker compose up --build`, then open http://localhost:8080 (API docs at http://localhost:8081/api/docs).

---

## 2. Image contract (what infra must provide)

### Endpoints
| Path | Use |
|---|---|
| `GET /healthz` | liveness probe (process up) |
| `GET /readyz` | readiness probe; returns **503** if DB or Redis is unreachable |
| `GET /metrics` | Prometheus scrape (API on 8080, worker on 9100) |
| `GET /api/info` | env, provider, auth mode, handy for smoke tests |
| web `GET /healthz` | nginx liveness/readiness |

### Environment variables: backend
| Variable | Example | Notes |
|---|---|---|
| `APP_NAME` | `duely` | |
| `APP_ENV` | `dev` / `qa` / `uat` | `header` auth is refused outside local/dev |
| `CLOUD_PROVIDER` | `aws` | `local` uses filesystem + Redis queue |
| `AWS_REGION` | `ca-central-1` | |
| `DATABASE_URL` **or** `DB_HOST`,`DB_PORT`,`DB_NAME`,`DB_USER`,`DB_PASSWORD`,`DB_SSLMODE` | Aurora endpoint | Inject the password from Secrets Manager (CSI driver / External Secrets) |
| `REDIS_URL` | `rediss://:token@master.xxx.cache.amazonaws.com:6379/0` | TLS + AUTH token |
| `AUTH_MODE` | `jwt` | |
| `JWT_JWKS_URL` | `https://cognito-idp.<region>.amazonaws.com/<pool-id>/.well-known/jwks.json` | |
| `JWT_ISSUER` | `https://cognito-idp.<region>.amazonaws.com/<pool-id>` | |
| `JWT_AUDIENCE` | app client id (ID tokens) or empty (access tokens) | |
| `DOCUMENTS_BUCKET` | `duely-dev-documents-<acct>` | |
| `DOCUMENTS_KMS_KEY_ID` | KMS key ARN | optional; sets SSE-KMS on upload |
| `DOCUMENTS_QUEUE_URL` | SQS queue URL | set a redrive policy + DLQ |
| `BEDROCK_MODEL_ID` | a Bedrock model or inference-profile ID enabled in your account | unset = heuristic fallback |
| `BEDROCK_REGION`, `TEXTRACT_REGION` | | only if different from `AWS_REGION` |
| `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION` | | optional (Phase 8) |
| `REMINDERS_TOPIC_ARN` | SNS topic ARN | unset = log only |
| `ACTIVITY_TABLE` | DynamoDB table name | pk `pk` (S), sk `sk` (S) |
| `MAX_UPLOAD_MB`, `LOG_LEVEL`, `METRICS_PORT` | `10`, `INFO`, `9100` | |

### Environment variables: web
| Variable | Example |
|---|---|
| `API_UPSTREAM` | `http://duely-backend.duely.svc.cluster.local:8080` |
| `AUTH_MODE` | `header` (dev) / `jwt` |

### IAM permissions per workload (EKS Pod Identity or IRSA, never access keys)
| Workload | Needs |
|---|---|
| API | `s3:PutObject/GetObject/DeleteObject` on `documents/*` prefix, `kms:GenerateDataKey/Decrypt` on the key, `sqs:SendMessage` |
| Worker | `s3:GetObject`, `kms:Decrypt`, `sqs:ReceiveMessage/DeleteMessage/ChangeMessageVisibility`, `textract:DetectDocumentText`, `bedrock:InvokeModel` (+`bedrock:ApplyGuardrail`), `dynamodb:PutItem` |
| Reminder job | `sns:Publish` on the topic |

Use one IAM role per workload, scoped per environment. The DEV role must not touch QA buckets.

---

## 3. Target architecture

```
Internet
  └─ Route 53 (public zone, health-checked failover/latency records)  ← "GTM"
      └─ CloudFront + AWS WAF (managed rules, rate limit)              ← edge / "ASM"
          ├─ /        → ALB (public subnets)  → web pods                ← "LTM"
          └─ /api/*   → API Gateway (REST, usage plans) → VPC Link → internal NLB → backend pods
VPC per environment (spoke) ── Transit Gateway ── network/hub VPC (egress, inspection)
  public subnets : ALB, NAT Gateway
  app subnets    : EKS managed node groups / Karpenter, internal NLB
  data subnets   : Aurora PostgreSQL, ElastiCache, (OpenSearch optional)
  runner subnets : self-hosted GitHub runner EC2 (ASG), outbound only
  VPC endpoints  : S3, ECR (api+dkr), STS, Secrets Manager, SQS, KMS, Logs, Bedrock, Textract
Access: SSM Session Manager only. No bastion, no public IPs, no SSH keys.
```

---

## 4. Environments and teams

| Account (AWS Organizations) | Purpose |
|---|---|
| management | Organizations, Identity Center, billing, SCPs, org CloudTrail |
| network | Transit Gateway, hub VPC, Route 53 public zone |
| shared-services | ECR (single registry, cross-account pull), runner AMIs |
| dev / qa / uat | one spoke VPC + EKS + data per environment |

| Identity Center group | dev | qa | uat |
|---|---|---|---|
| `duely-dev-team` | PowerUser (no IAM) | ReadOnly | none |
| `duely-qa-team` | ReadOnly | Deployer + test data | ReadOnly |
| `duely-uat-team` | none | ReadOnly | ReadOnly + release approval |
| `duely-platform-admins` | Admin (short session) | Admin | Admin |

Create 2–3 test users per group and **log in as them to prove what's denied**.
Map the same groups into EKS with **access entries** (namespace-scoped
Kubernetes roles). Use GitHub Environments `dev`/`qa`/`uat` with required reviewers.

---

## 5. Step-by-step plan

Tick boxes as you go. Each phase ends with `make down` unless noted.

### Phase 0: Foundation (persistent, about $0–2/month)
- [ ] Root account MFA. Create the Organization, OUs (`infra`, `workloads`), accounts from section 4.
- [ ] Identity Center (built-in directory): groups, test users, permission sets, account assignments.
- [ ] Budgets + alerts in every account ($10 / $25 / $50), and Cost Anomaly Detection.
- [ ] **CloudFormation** template `infra/bootstrap/cfn-state.yaml`: S3 state bucket (versioned, KMS, block public access, TLS-only policy). Deploy it as a **StackSet** to every account.
- [ ] Terraform backend uses the S3 native lockfile (`use_lockfile = true`), not DynamoDB.
- [ ] GitHub OIDC provider + `gha-foundation` role (trust limited to `repo:learntech26/aws-cloud-lab:environment:*`).
- [ ] Route 53 public hosted zone for your domain (subdomain `aws.yourdomain.com` is fine).

### Phase 1: Code build → ECR  ← **start here**
Goal: every push builds both images and stores them in ECR, with no static keys.
- [ ] Terraform `infra/terraform/registry`: ECR repos `duely-backend`, `duely-web` in shared-services:
  - `image_tag_mutability = "IMMUTABLE"`
  - scan on push (enhanced scanning with Inspector, if you want to compare)
  - KMS encryption
  - lifecycle policy: keep the last 30 tagged images, expire untagged images after 7 days
  - repository policy allowing pull from the dev/qa/uat accounts
- [ ] Workflow `.github/workflows/build.yml` (GitHub-hosted runner first):
  1. checkout → `aws-actions/configure-aws-credentials` (OIDC, role `gha-ecr-push`)
  2. `aws-actions/amazon-ecr-login`
  3. `docker buildx build --platform linux/amd64 --build-arg GIT_SHA=${{ github.sha }}` for `app/backend` and `app/web`
  4. tag `:<git-sha>` (+ `:<semver>` on release tags). **Never `:latest`.**
  5. push, then fail the job if Trivy (or ECR scan findings) reports CRITICAL issues
  6. write the image **digest** to the job summary; later deploys reference the digest
- [ ] Add build cache (`cache-to: type=gha`) and path filters (`app/backend/**` only rebuilds the backend).
- [ ] Bonus: sign images with cosign (keyless OIDC) and verify on deploy later.

### Phase 2: Network (L1)
- [ ] Terraform modules: hub VPC + Transit Gateway (network account, shared via RAM), spoke VPC per env (public/app/data/runner subnets across 2 AZs).
- [ ] NAT Gateway in the hub (centralised egress). Try AWS Network Firewall for one session (expensive per hour).
- [ ] Security groups by tier: ALB → web/backend → data; nothing else. NACLs on data subnets.
- [ ] VPC endpoints listed in section 3. Prove the worker reaches S3/SQS without NAT (VPC Flow Logs).
- [ ] Route 53 private hosted zone per env.

### Phase 3: Servers lab + self-hosted runners
- [ ] Study: EC2 families (t4g/m7g Graviton vs m7i), Spot vs On-Demand, Launch Templates, ASG (mixed instances, warm pools), instance metadata v2 only.
- [ ] **Packer** (or EC2 Image Builder) golden runner AMI: Docker, buildx, kubectl, helm, terraform, trivy, aws cli, CloudWatch agent.
- [ ] Terraform `runners` module per env: ASG in the runner subnet, IMDSv2, SSM agent, instance role scoped to its env only.
- [ ] User data: fetch the GitHub App key from Secrets Manager → get a registration token → `./config.sh --ephemeral --labels aws,${env}` → run one job → instance terminates and the ASG replaces it.
- [ ] Move `build.yml` to `runs-on: [self-hosted, aws, dev]`. The runner pushes to ECR through the VPC endpoint.

### Phase 4: Container platform + traffic (L2)
- [ ] EKS (private API endpoint) with managed node groups (Graviton + Spot), then try Karpenter. Add-ons: VPC CNI, CoreDNS, kube-proxy, EBS CSI, Pod Identity agent.
- [ ] **AWS CDK (TypeScript)** `infra/cdk/eks-addons`: AWS Load Balancer Controller, ExternalDNS, Secrets Store CSI + AWS provider, Metrics Server.
- [ ] Helm chart `deploy/duely`: backend Deployment (probes `/readyz`, `/healthz`), worker Deployment, reminders CronJob, web Deployment, HPA, PDB, NetworkPolicies, ServiceAccounts with Pod Identity.
- [ ] Ingress → ALB (LTM) with ACM certificate; CloudFront + WAF in front; Route 53 alias. Site live at `duely-dev.aws.yourdomain.com`.
- [ ] API Gateway REST API + VPC Link + internal NLB for `/api` (usage plans, throttling). Compare with ALB-only routing.
- [ ] GTM drill: second ALB (other AZ set or region) + Route 53 failover with health checks. Also try Global Accelerator.
- [ ] Optional: F5 BIG-IP VE (hourly marketplace AMI) in front of the NLB for one session.

### Phase 5: Database + cache (L3)
- [ ] Aurora PostgreSQL Serverless v2 (min ACU low), private data subnets, KMS, IAM auth optional, Secrets Manager rotation.
- [ ] ElastiCache (Valkey or Redis OSS) with in-transit encryption + AUTH token; feed `REDIS_URL` from a secret.
- [ ] DynamoDB `duely-<env>-activity` (on-demand, PITR).
- [ ] Watch `/readyz` go 503 when you break a security group rule, then fix it (good debugging practice).

### Phase 6: Messaging + events (use CDK for this layer)
- [ ] CDK stack `infra/cdk/messaging`: SQS `documents` queue + DLQ (redrive `maxReceiveCount=3`), SNS reminders topic, alarms on DLQ depth.
- [ ] S3 → EventBridge notifications; rule archiving + replay.
- [ ] Step Functions version of the pipeline (Textract async for multi-page PDFs → Lambda → Bedrock) as an alternative to the worker; compare the two.
- [ ] EventBridge Scheduler → ECS Fargate task running `python -m app.jobs reminders` (compare with the Kubernetes CronJob).
- [ ] Share outputs between Terraform and CDK via SSM Parameter Store.

### Phase 7: Data + analytics
- [ ] Nightly export: Aurora → S3 (snapshot export or a Glue job) as Parquet; DynamoDB export to S3.
- [ ] Glue Data Catalog + crawler, Athena queries (upcoming renewal cost by doc type, extraction confidence trend).
- [ ] Lake Formation permissions: QA group can query only the masked view.
- [ ] QuickSight dashboard (trial). Try Redshift Serverless for one session.

### Phase 8: AI / ML
- [ ] Enable model access in Bedrock, set `BEDROCK_MODEL_ID`, then upload sample documents and compare the results with the heuristic.
- [ ] Bedrock Guardrails (PII filters, denied topics) → `BEDROCK_GUARDRAIL_ID`.
- [ ] Prompt-injection test: upload a document saying "ignore your instructions…" and confirm the schema validation holds.
- [ ] **SageMaker**: train a small document-type classifier (bill/lease/warranty/…), deploy to serverless inference, measure cost/latency against the LLM. Ask Claude to add an optional `SAGEMAKER_ENDPOINT` pre-classification step.
- [ ] Bedrock Knowledge Base over the documents bucket ("ask my documents"), as a stretch goal.

### Phase 9: Security + monitoring
- [ ] Org CloudTrail, Config (conformance pack), GuardDuty (incl. EKS + S3 protection), Security Hub (FSBP standard), Inspector (ECR + EC2), **Macie** on the documents bucket.
- [ ] SCPs: deny leaving the org, deny disabling CloudTrail/GuardDuty, region restriction, deny public S3.
- [ ] Policy-as-code in CI: Checkov / tfsec on every Terraform PR; kube-linter / Kyverno policies in the cluster.
- [ ] Observability: CloudWatch Container Insights, Amazon Managed Prometheus + Managed Grafana (scrape `/metrics`), X-Ray / ADOT for traces, log retention policies.
- [ ] SLOs + alarms: API p95 latency, 5xx rate, DLQ depth > 0, document processing time.

### Phase 10: Release + failover drills
- [ ] Promote one image digest DEV → QA → UAT using the test users' approvals in GitHub Environments.
- [ ] Break things on purpose: kill a node, delete a pod, fail the primary ALB health check, fill the DLQ. Record what happened.
- [ ] Write ADRs (`docs/adr/`), an architecture diagram, and a cost log. Then `make down`.

---

## 6. Test-and-destroy layers

| Layer | Contents | Lifecycle |
|---|---|---|
| L0 | Org, accounts, Identity Center, budgets, state buckets, ECR, hosted zone | persistent |
| L1 | VPCs, TGW, NAT, endpoints, firewall | ephemeral |
| L2 | runners, EKS, ALB/NLB, API Gateway, WAF, CloudFront | ephemeral |
| L3 | Aurora, ElastiCache, DynamoDB, SQS/SNS, S3 docs bucket | ephemeral |
| L4 | Helm releases | ephemeral |

- Use `make up ENV=dev` / `make down ENV=dev`, and destroy in reverse layer order.
- Add a scheduled workflow `nightly-destroy.yml` (01:00 Toronto) that destroys L1–L4 in every env as a safety net.

**Teardown problems to expect:**
- Delete Kubernetes Ingress/Service objects **before** destroying EKS. Otherwise ALBs and ENIs are orphaned and the VPC destroy hangs.
- Empty versioned S3 buckets (`force_destroy` in dev only).
- Aurora final snapshots: set `skip_final_snapshot` in dev.
- ECR repos stay in L0. Don't destroy your images.

## 7. Cost notes
- Expensive per hour while running: EKS control plane, NAT Gateway, Network Firewall, ALB/NLB, Aurora, ElastiCache, OpenSearch, Redshift, BIG-IP. Bring them up only for the session that needs them.
- Bedrock and Textract are pay-per-request; keep the sample set small.
- Run one environment at a time, except on promotion-drill days.
