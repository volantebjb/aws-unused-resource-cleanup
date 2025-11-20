# The IAM statements of each function. Delete and tag rights are only added when the check's
# dry_run is false. A Deny statement also blocks deleting anything with the keep tag, in case
# the code ever has a bug.

locals {
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
  account_id = data.aws_caller_identity.current.account_id

  rds_prefix = "arn:${local.partition}:rds:${local.region}:${local.account_id}"
  ec2_prefix = "arn:${local.partition}:ec2:${local.region}:${local.account_id}"
  iam_prefix = "arn:${local.partition}:iam::${local.account_id}"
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
    ebs-volumes = [
      {
        Sid      = "MarkVolumes"
        Effect   = "Allow"
        Action   = ["ec2:CreateTags", "ec2:DeleteTags"]
        Resource = "${local.ec2_prefix}:volume/*"
        Condition = {
          "ForAllValues:StringEquals" = {
            "aws:TagKeys" = ["cleanup:unused-since", "cleanup:snapshot-id"]
          }
        }
      },
      {
        Sid      = "SnapshotBeforeDelete"
        Effect   = "Allow"
        Action   = "ec2:CreateSnapshot"
        Resource = ["${local.ec2_prefix}:volume/*", "arn:${local.partition}:ec2:${local.region}::snapshot/*"]
      },
      {
        Sid      = "TagNewSnapshots"
        Effect   = "Allow"
        Action   = "ec2:CreateTags"
        Resource = "arn:${local.partition}:ec2:${local.region}::snapshot/*"
        Condition = {
          StringEquals = { "ec2:CreateAction" = "CreateSnapshot" }
        }
      },
      {
        Sid      = "DeleteVolumes"
        Effect   = "Allow"
        Action   = "ec2:DeleteVolume"
        Resource = "${local.ec2_prefix}:volume/*"
      },
      {
        Sid       = "NeverDeleteKeptVolumes"
        Effect    = "Deny"
        Action    = "ec2:DeleteVolume"
        Resource  = "${local.ec2_prefix}:volume/*"
        Condition = local.keep_tag_condition
      },
    ]
    elastic-ips = [
      {
        Sid      = "MarkAddresses"
        Effect   = "Allow"
        Action   = ["ec2:CreateTags", "ec2:DeleteTags"]
        Resource = "${local.ec2_prefix}:elastic-ip/*"
        Condition = {
          "ForAllValues:StringEquals" = { "aws:TagKeys" = ["cleanup:unused-since"] }
        }
      },
      {
        Sid      = "ReleaseAddresses"
        Effect   = "Allow"
        Action   = "ec2:ReleaseAddress"
        Resource = "${local.ec2_prefix}:elastic-ip/*"
      },
      {
        Sid       = "NeverReleaseKeptAddresses"
        Effect    = "Deny"
        Action    = "ec2:ReleaseAddress"
        Resource  = "${local.ec2_prefix}:elastic-ip/*"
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

    ebs-volumes = concat(
      [
        {
          # DescribeVolumes and DescribeSnapshots have no resource type, so they need "*"
          Sid      = "ListVolumesAndSnapshots"
          Effect   = "Allow"
          Action   = ["ec2:DescribeVolumes", "ec2:DescribeSnapshots"]
          Resource = "*"
        },
      ],
      [for statement in local.live_statements["ebs-volumes"] : statement if local.live["ebs-volumes"]],
      local.read_slack_url,
    )

    elastic-ips = concat(
      [
        {
          # DescribeAddresses has no resource type, so it needs "*"
          Sid      = "ListAddresses"
          Effect   = "Allow"
          Action   = "ec2:DescribeAddresses"
          Resource = "*"
        },
      ],
      [for statement in local.live_statements["elastic-ips"] : statement if local.live["elastic-ips"]],
      local.read_slack_url,
    )

    iam-audit = concat(
      [
        {
          # The IAM list calls have no resource type, so they need "*". They only read
          Sid      = "ListIamEntities"
          Effect   = "Allow"
          Action   = ["iam:ListRoles", "iam:ListUsers", "iam:ListPolicies"]
          Resource = "*"
        },
        {
          Sid    = "ReadIamTagsAndLastUse"
          Effect = "Allow"
          Action = [
            "iam:ListRoleTags",
            "iam:GetRole",
            "iam:ListUserTags",
            "iam:GetUser",
            "iam:ListAccessKeys",
            "iam:GetAccessKeyLastUsed",
            "iam:ListPolicyTags",
          ]
          Resource = [
            "${local.iam_prefix}:role/*",
            "${local.iam_prefix}:user/*",
            "${local.iam_prefix}:policy/*",
          ]
        },
        {
          Sid      = "ReadExclusionList"
          Effect   = "Allow"
          Action   = "ssm:GetParameter"
          Resource = aws_ssm_parameter.iam_audit_exclusions.arn
        },
      ],
      local.read_slack_url,
    )
  }
}
