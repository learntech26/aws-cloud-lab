# infra/ (yours to build)

Suggested layout. See `docs/PLAN.md` for what goes in each folder and in which phase.

```
infra/
  bootstrap/        CloudFormation: state bucket (StackSet to all accounts)
  terraform/
    modules/        network, identity, registry, runners, cluster, data, messaging, ai, security, monitoring
    envs/
      shared/       L0: registry, identity, budgets, DNS
      dev/ qa/ uat/ L1–L3 per environment (separate state per env and layer)
  cdk/              AWS CDK (TypeScript): EKS add-ons, messaging layer
  packer/           golden image for the self-hosted GitHub runner VMs
Makefile            make up ENV=dev / make down ENV=dev
```
