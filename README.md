# Duely on AWS

Duely is a deadline radar for everyday paperwork. Upload a lease, insurance policy, warranty or bill, and it finds the deadlines (renewals, cancellation windows, payments), explains what to do and reminds you in time.

This repo is a **AWS learning lab**: the application is complete and ready to run,
and the infrastructure is yours to build, starting from the code build and image push to **Amazon ECR**.

- **Plan:** [docs/PLAN.md](docs/PLAN.md). Read it first; Phase 1 is "code build → Amazon ECR".
- **App:** `app/backend` (Python FastAPI: API, worker and jobs in one image) and `app/web` (static SPA on nginx).
- **Infra (you):** `infra/`, `.github/workflows/`, `deploy/`.

## Run it locally (no cloud needed)
```bash
docker compose up --build
# Web:      http://localhost:8080
# API docs: http://localhost:8081/api/docs
```
Local mode uses PostgreSQL, Redis (also used as the queue) and the local filesystem.
AI steps fall back to simple heuristics, so everything works without cloud credentials.
Set `CLOUD_PROVIDER=aws` and the variables in the plan's *Image contract* to use real AWS services.

## Images to build
| Image | Context | Dockerfile |
|---|---|---|
| `duely-backend` | `app/backend` | `app/backend/Dockerfile` |
| `duely-web` | `app/web` | `app/web/Dockerfile` |

Build for `linux/amd64` (your runners and nodes), pass `--build-arg GIT_SHA=<commit>`,
tag with the commit SHA, and deploy by **digest**.

## Layout
```
app/
  backend/      FastAPI app, worker, scheduled jobs, Dockerfile
  web/          SPA + nginx template, Dockerfile
docs/PLAN.md    the step-by-step lab plan
infra/          ← you: Terraform, native IaC, code-based IaC, bootstrap
deploy/         ← you: Helm chart
.github/        ← you: workflows (build → scan → push → deploy)
```
