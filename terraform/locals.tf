# Every setting of this deploy. Change the values here; there are no input variables
locals {
  project_name = "aws-unused-resource-cleanup"
  environment  = "dev"
  owner        = "platform-team"
  aws_region   = "us-east-1"

  runtime            = "python3.13"
  log_retention_days = 30
  schedule_timezone  = "UTC"

  # The Slack incoming webhook URL is a secret. Put it in SSM by hand, so it is never in the
  # Terraform state:
  #   aws ssm put-parameter --type SecureString --name <this name> --value <webhook URL>
  # An empty string turns Slack off; the report is then only in the logs.
  slack_webhook_parameter = "/${local.project_name}/slack-webhook-url"

  # A resource with this tag is never deleted. The IAM policies also deny it
  keep_tag_key   = "cleanup:keep"
  keep_tag_value = "true"

  # dry_run = true: the function only reports, and its role has no delete rights at all.
  # Set it to false for one check after you have read a few dry-run reports.
  checks = {
    rds-snapshots = {
      description = "Deletes manual RDS snapshots older than MIN_AGE_DAYS, keeps the newest per database"
      handler     = "cleanup.rds_snapshots.handler"
      dry_run     = true
      schedule    = "cron(0 3 * * ? *)"
      timeout     = 300
      settings    = { MIN_AGE_DAYS = "30", KEEP_LATEST = "1" }
    }
    ebs-volumes = {
      description = "Deletes EBS volumes unattached for GRACE_DAYS, after a snapshot"
      handler     = "cleanup.ebs_volumes.handler"
      dry_run     = true
      schedule    = "cron(15 3 * * ? *)"
      timeout     = 300
      settings    = { GRACE_DAYS = "7", SNAPSHOT_BEFORE_DELETE = "true" }
    }
    elastic-ips = {
      description = "Releases Elastic IPs unassociated for GRACE_DAYS"
      handler     = "cleanup.elastic_ips.handler"
      dry_run     = true
      schedule    = "cron(30 3 * * ? *)"
      timeout     = 120
      settings    = { GRACE_DAYS = "7" }
    }
    iam-audit = {
      description = "Weekly report of unused IAM roles, users and policies; never deletes"
      handler     = "cleanup.iam_audit.handler"
      # The audit never deletes, so dry run means nothing for it
      dry_run  = true
      schedule = "cron(0 9 ? * MON *)"
      timeout  = 600
      settings = {
        UNUSED_DAYS         = "90"
        CHECK_LAST_USED     = "true"
        ENVIRONMENT         = local.environment
        EXCLUSION_PARAMETER = local.iam_audit_exclusion_parameter
      }
    }
  }

  # IAM entities the audit must not report. `*` works in an ARN
  iam_audit_exclusion_parameter = "/${local.project_name}/iam-audit-exclusions"
  iam_audit_exclusions = [
    # { arn = "arn:aws:iam::*:role/break-glass-*", reason = "emergency access, used rarely on purpose" },
  ]
}
