variable "name" {
  description = "Function name. Also the start of the role, policy, log group and schedule names."
  type        = string
}

variable "description" {
  description = "What the function does. Used for the function, role and policy descriptions."
  type        = string
}

variable "handler" {
  description = "Python handler, for example cleanup.rds_snapshots.handler."
  type        = string
}

variable "runtime" {
  description = "Lambda runtime."
  type        = string
}

variable "package_path" {
  description = "Path of the zip file with the code."
  type        = string
}

variable "package_hash" {
  description = "Base64 SHA-256 of the zip file, so a code change makes a new deploy."
  type        = string
}

variable "timeout" {
  description = "Function timeout in seconds."
  type        = number
}

variable "memory_size" {
  description = "Function memory in MB."
  type        = number
}

variable "environment" {
  description = "Env vars of the function. No secrets here: the Slack URL stays in SSM."
  type        = map(string)
}

variable "policy_statements" {
  description = "IAM statements of the function's own policy. The module adds the log statement."
  type        = any
}

variable "schedule_expression" {
  description = "EventBridge Scheduler expression, for example cron(0 9 ? * MON *)."
  type        = string
}

variable "schedule_timezone" {
  description = "Time zone of the schedule."
  type        = string
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps the function logs."
  type        = number
}

variable "partition" {
  description = "AWS partition, for ARNs."
  type        = string
}

variable "region" {
  description = "AWS region, for ARNs."
  type        = string
}

variable "account_id" {
  description = "AWS account ID, for ARNs and trust conditions."
  type        = string
}
