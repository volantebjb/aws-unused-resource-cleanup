# Plan tests with mock providers: no AWS credentials, no AWS calls, nothing is created.
# Run: terraform test (in the terraform folder).

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1" }
  }
}

mock_provider "archive" {
  mock_data "archive_file" {
    defaults = {
      output_path         = "build/cleanup.zip"
      output_base64sha256 = "bW9jaw=="
    }
  }
}

run "default_is_dry_run_with_no_delete_rights" {
  command = plan

  assert {
    condition     = length(module.check) == 4
    error_message = "Expected 4 functions: rds-snapshots, ebs-volumes, elastic-ips, iam-audit."
  }

  assert {
    condition     = alltrue([for name, check in local.checks : check.dry_run])
    error_message = "Every check must start in dry run."
  }

  assert {
    condition = alltrue([
      for name, check in module.check : length([
        for statement in check.policy.Statement : statement
        if length(setintersection(
          toset(flatten([statement.Action])),
          toset([
            "rds:DeleteDBSnapshot", "rds:DeleteDBClusterSnapshot", "ec2:DeleteVolume",
            "ec2:ReleaseAddress", "ec2:CreateTags", "ec2:DeleteTags", "ec2:CreateSnapshot",
          ])
        )) > 0
      ]) == 0
    ])
    error_message = "In dry run no function may have a delete or tag right."
  }

  assert {
    condition = (
      [for s in module.check["rds-snapshots"].policy.Statement : s.Sid] ==
      ["ListSnapshots", "ReadSlackWebhookUrl", "WriteOwnLogs"]
    )
    error_message = "rds-snapshots dry-run policy has the wrong statements."
  }

  assert {
    condition = (
      module.check["rds-snapshots"].policy.Statement[2].Resource ==
      ["arn:aws:logs:us-east-1:111122223333:log-group:/aws/lambda/aws-unused-resource-cleanup-rds-snapshots:*"]
    )
    error_message = "A function may only write to its own log group."
  }

  assert {
    condition = (
      module.check["rds-snapshots"].policy.Statement[1].Resource ==
      "arn:aws:ssm:us-east-1:111122223333:parameter/aws-unused-resource-cleanup/slack-webhook-url"
    )
    error_message = "The Slack URL read must name the one parameter."
  }

  assert {
    condition = (
      [for s in module.check["iam-audit"].policy.Statement : s.Sid] ==
      ["ListIamEntities", "ReadIamTagsAndLastUse", "ReadExclusionList", "ReadSlackWebhookUrl", "WriteOwnLogs"]
    )
    error_message = "iam-audit policy has the wrong statements."
  }

  assert {
    condition = alltrue([
      for s in module.check["iam-audit"].policy.Statement :
      alltrue([for a in flatten([s.Action]) : startswith(a, "iam:List") || startswith(a, "iam:Get") || !startswith(a, "iam:")])
    ])
    error_message = "The IAM audit may only list and read IAM."
  }

  assert {
    condition     = module.check["iam-audit"].schedule_expression == "cron(0 9 ? * MON *)"
    error_message = "The IAM audit runs on Monday 09:00 UTC."
  }

  assert {
    condition     = module.check["ebs-volumes"].function_role_name == "aws-unused-resource-cleanup-ebs-volumes-function"
    error_message = "Wrong role name."
  }

  assert {
    condition     = aws_ssm_parameter.iam_audit_exclusions.value == "[]"
    error_message = "The exclusion list starts empty."
  }
}

run "live_statements_delete_only_with_a_keep_tag_deny" {
  command = plan

  # These statements are added to a check's policy when its dry_run is set to false.

  assert {
    condition = alltrue([
      for name, statements in local.live_statements :
      length([for s in statements : s if s.Effect == "Deny" && try(s.Condition.StringEqualsIgnoreCase["aws:ResourceTag/cleanup:keep"], "") == "true"]) == 1
    ])
    error_message = "Each live check needs exactly one Deny for resources with cleanup:keep=true."
  }

  assert {
    condition = (
      [for s in local.live_statements["rds-snapshots"] : [s.Sid, s.Effect, s.Action]] ==
      [
        ["DeleteSnapshots", "Allow", ["rds:DeleteDBSnapshot", "rds:DeleteDBClusterSnapshot"]],
        ["NeverDeleteKeptSnapshots", "Deny", ["rds:DeleteDBSnapshot", "rds:DeleteDBClusterSnapshot"]],
      ]
    )
    error_message = "rds-snapshots live rights are wrong."
  }

  assert {
    condition = (
      local.live_statements["rds-snapshots"][0].Resource ==
      ["arn:aws:rds:us-east-1:111122223333:snapshot:*", "arn:aws:rds:us-east-1:111122223333:cluster-snapshot:*"]
    )
    error_message = "RDS deletes must be limited to snapshots of this account and region."
  }

  assert {
    condition = (
      [for s in local.live_statements["ebs-volumes"] : s.Sid] ==
      ["MarkVolumes", "SnapshotBeforeDelete", "TagNewSnapshots", "DeleteVolumes", "NeverDeleteKeptVolumes"]
    )
    error_message = "ebs-volumes live rights are wrong."
  }

  assert {
    condition = (
      local.live_statements["ebs-volumes"][0].Condition["ForAllValues:StringEquals"]["aws:TagKeys"] ==
      ["cleanup:unused-since", "cleanup:snapshot-id"]
    )
    error_message = "The EBS function may only write its own tags."
  }

  assert {
    condition = (
      [for s in local.live_statements["elastic-ips"] : [s.Sid, s.Action, s.Resource]] ==
      [
        ["MarkAddresses", ["ec2:CreateTags", "ec2:DeleteTags"], "arn:aws:ec2:us-east-1:111122223333:elastic-ip/*"],
        ["ReleaseAddresses", "ec2:ReleaseAddress", "arn:aws:ec2:us-east-1:111122223333:elastic-ip/*"],
        ["NeverReleaseKeptAddresses", "ec2:ReleaseAddress", "arn:aws:ec2:us-east-1:111122223333:elastic-ip/*"],
      ]
    )
    error_message = "elastic-ips live rights are wrong."
  }

  assert {
    condition     = module.check["elastic-ips"].policy.Statement[0].Resource == "*"
    error_message = "DescribeAddresses has no resource type, so it needs *."
  }
}
