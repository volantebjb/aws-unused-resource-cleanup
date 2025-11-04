locals {
  log_group_name = "/aws/lambda/${var.name}"
  log_group_arn  = "arn:${var.partition}:logs:${var.region}:${var.account_id}:log-group:${local.log_group_name}"
  function_arn   = "arn:${var.partition}:lambda:${var.region}:${var.account_id}:function:${var.name}"

  policy = {
    Version = "2012-10-17"
    Statement = concat(var.policy_statements, [
      {
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = ["${local.log_group_arn}:*"]
      },
    ])
  }
}

resource "aws_cloudwatch_log_group" "this" {
  name              = local.log_group_name
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "function" {
  name        = "${var.name}-function"
  description = "Execution role of the ${var.name} Lambda: ${var.description}"
  # No aws:SourceAccount or aws:SourceArn condition: the Lambda service does not send them when
  # it takes an execution role, so such a condition would stop the function from starting.
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "LambdaTakesRole"
        Effect    = "Allow"
        Principal = { Service = "lambda.amazonaws.com" }
        Action    = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_policy" "function" {
  name        = "${var.name}-function"
  description = "Rights of the ${var.name} Lambda: ${var.description}"
  policy      = jsonencode(local.policy)
}

resource "aws_iam_role_policy_attachment" "function" {
  role       = aws_iam_role.function.name
  policy_arn = aws_iam_policy.function.arn
}

resource "aws_lambda_function" "this" {
  function_name    = var.name
  description      = var.description
  role             = aws_iam_role.function.arn
  handler          = var.handler
  runtime          = var.runtime
  architectures    = ["arm64"]
  filename         = var.package_path
  source_code_hash = var.package_hash
  timeout          = var.timeout
  memory_size      = var.memory_size

  environment {
    variables = var.environment
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.this.name
  }

  depends_on = [aws_iam_role_policy_attachment.function, aws_cloudwatch_log_group.this]
}

resource "aws_iam_role" "scheduler" {
  name        = "${var.name}-scheduler"
  description = "Role EventBridge Scheduler takes to start the ${var.name} Lambda"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "SchedulerTakesRole"
        Effect    = "Allow"
        Principal = { Service = "scheduler.amazonaws.com" }
        Action    = "sts:AssumeRole"
        Condition = {
          StringEquals = { "aws:SourceAccount" = var.account_id }
          ArnEquals = {
            "aws:SourceArn" = "arn:${var.partition}:scheduler:${var.region}:${var.account_id}:schedule/default/${var.name}"
          }
        }
      },
    ]
  })
}

resource "aws_iam_policy" "scheduler" {
  name        = "${var.name}-scheduler"
  description = "Lets EventBridge Scheduler start only the ${var.name} Lambda"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeOneFunction"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = [local.function_arn, "${local.function_arn}:*"]
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "scheduler" {
  role       = aws_iam_role.scheduler.name
  policy_arn = aws_iam_policy.scheduler.arn
}

resource "aws_scheduler_schedule" "this" {
  name                         = var.name
  description                  = "Starts the ${var.name} Lambda"
  schedule_expression          = var.schedule_expression
  schedule_expression_timezone = var.schedule_timezone

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.this.arn
    role_arn = aws_iam_role.scheduler.arn

    # No retries: a failed run is in the logs, and the next scheduled run tries again
    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}
