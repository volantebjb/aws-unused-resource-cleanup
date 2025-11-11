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
