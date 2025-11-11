# The IAM statements of each function. Delete and tag rights are only added when the check's
# dry_run is false. A Deny statement also blocks deleting anything with the keep tag, in case
# the code ever has a bug.

locals {
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
  account_id = data.aws_caller_identity.current.account_id

  rds_prefix = "arn:${local.partition}:rds:${local.region}:${local.account_id}"
  ssm_prefix = "arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter"

  live = { for name, check in local.checks : name => !check.dry_run }

  keep_tag_condition = {
    StringEqualsIgnoreCase = { "aws:ResourceTag/${local.keep_tag_key}" = local.keep_tag_value }
  }

  read_slack_url = [for statement in [
    {
      Sid      = "ReadSlackWebhookUrl"
      Effect   = "Allow"
      Action   = "ssm:GetParameter"
      Resource = "${local.ssm_prefix}${local.slack_webhook_parameter}"
    },
  ] : statement if local.slack_webhook_parameter != ""]

  # Delete and tag rights. Only added when the check's dry_run is false
  live_statements = {
    rds-snapshots = [
      {
        Sid      = "DeleteSnapshots"
        Effect   = "Allow"
        Action   = ["rds:DeleteDBSnapshot", "rds:DeleteDBClusterSnapshot"]
        Resource = ["${local.rds_prefix}:snapshot:*", "${local.rds_prefix}:cluster-snapshot:*"]
      },
      {
        Sid       = "NeverDeleteKeptSnapshots"
        Effect    = "Deny"
        Action    = ["rds:DeleteDBSnapshot", "rds:DeleteDBClusterSnapshot"]
        Resource  = ["${local.rds_prefix}:snapshot:*", "${local.rds_prefix}:cluster-snapshot:*"]
        Condition = local.keep_tag_condition
      },
    ]
  }

  statements = {
    rds-snapshots = concat(
      [
        {
          Sid    = "ListSnapshots"
          Effect = "Allow"
          Action = ["rds:DescribeDBSnapshots", "rds:DescribeDBClusterSnapshots"]
          Resource = [
            "${local.rds_prefix}:db:*",
            "${local.rds_prefix}:snapshot:*",
            "${local.rds_prefix}:cluster:*",
            "${local.rds_prefix}:cluster-snapshot:*",
          ]
        },
      ],
      [for statement in local.live_statements["rds-snapshots"] : statement if local.live["rds-snapshots"]],
      local.read_slack_url,
    )
  }
}
