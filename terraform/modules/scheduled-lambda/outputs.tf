output "function_name" {
  description = "Name of the Lambda function."
  value       = aws_lambda_function.this.function_name
}

output "function_role_name" {
  description = "Name of the function's execution role."
  value       = aws_iam_role.function.name
}

output "policy" {
  description = "The function's IAM policy as an object, for the plan tests."
  value       = local.policy
}

output "log_group_name" {
  description = "Name of the CloudWatch log group."
  value       = aws_cloudwatch_log_group.this.name
}

output "schedule_expression" {
  description = "When the function runs."
  value       = aws_scheduler_schedule.this.schedule_expression
}
