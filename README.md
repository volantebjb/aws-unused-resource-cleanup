# Cleanup Lambdas

Scheduled Lambdas that find unused AWS resources and report them to Slack. They delete only after
you turn dry run off. A weekly IAM audit reports unused roles, users and policies.

| Function | Finds | When dry run is off |
|---|---|---|
| `rds-snapshots` | Old manual RDS snapshots | Deletes them, keeps the newest of each database |
| `ebs-volumes` | Unattached EBS volumes | Tags, waits, takes a snapshot, deletes |
| `elastic-ips` | Unassociated Elastic IPs | Tags, waits, releases |
| `iam-audit` | Unused IAM roles, users and policies | Reports only |

The rules of each check are in the docstring of its file in [`src/cleanup/`](src/cleanup/).
Schedules, ages and the other settings are in [`terraform/locals.tf`](terraform/locals.tf).
[`docs/research.md`](docs/research.md) lists existing tools and when to use them.

## Deploy

1. Store the Slack webhook URL in SSM as a `SecureString`, so it stays out of the Terraform
   state. The parameter name and the command are next to `slack_webhook_parameter` in
   [`terraform/locals.tf`](terraform/locals.tf).
2. Edit `terraform/locals.tf`. Add a `backend` block if a team shares the state.
3. In `terraform/`, run `terraform init` and `terraform plan`, read the plan, then apply.

## Safe order of use

1. Deploy with `dry_run = true` (the default). The roles have no delete rights.
2. Read the Slack reports for a week or two.
3. Tag resources you want to keep with `cleanup:keep=true`.
4. Set `dry_run = false` for one check, plan, read the plan, apply. Repeat per check.

## Develop

You need uv and Terraform at the version in
[`terraform/.terraform-version`](terraform/.terraform-version).

```sh
uv sync
scripts/install-tools.sh
uv run lefthook install
scripts/check-all.sh
```
