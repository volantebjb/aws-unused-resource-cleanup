output "functions" {
  description = "Each check: its function name, log group and schedule."
  value = {
    for name, check in module.check : name => {
      function  = check.function_name
      log_group = check.log_group_name
      schedule  = check.schedule_expression
    }
  }
}

output "iam_audit_exclusion_parameter" {
  description = "SSM parameter with the IAM audit exclusion list."
  value       = aws_ssm_parameter.iam_audit_exclusions.name
}
