config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "all"
}

plugin "aws" {
  enabled = true
  version = "0.43.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}

# The root folder takes its settings from locals.tf, not from input variables, so it has no
# variables.tf. The module folder has one.
rule "terraform_standard_module_structure" {
  enabled = false
}
