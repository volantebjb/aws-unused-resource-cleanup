data "aws_partition" "current" {}
data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

# One zip for all functions: the cleanup package is small, and each function uses its own
# handler. boto3 is not in the zip: the Lambda runtime has it.
data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/build/cleanup.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc"]
}

resource "aws_ssm_parameter" "iam_audit_exclusions" {
  name        = local.iam_audit_exclusion_parameter
  description = "IAM audit exclusion list: a JSON list of {arn, reason}"
  type        = "String"
  value       = jsonencode(local.iam_audit_exclusions)
}

module "check" {
  source   = "./modules/scheduled-lambda"
  for_each = local.checks

  name         = "${local.project_name}-${each.key}"
  description  = each.value.description
  handler      = each.value.handler
  runtime      = local.runtime
  package_path = data.archive_file.code.output_path
  package_hash = data.archive_file.code.output_base64sha256
  timeout      = each.value.timeout
  memory_size  = 256

  environment = merge(each.value.settings, {
    DRY_RUN                 = tostring(each.value.dry_run)
    KEEP_TAG_KEY            = local.keep_tag_key
    KEEP_TAG_VALUE          = local.keep_tag_value
    SLACK_WEBHOOK_PARAMETER = local.slack_webhook_parameter
  })

  policy_statements   = local.statements[each.key]
  schedule_expression = each.value.schedule
  schedule_timezone   = local.schedule_timezone
  log_retention_days  = local.log_retention_days

  partition  = local.partition
  region     = local.region
  account_id = local.account_id
}
