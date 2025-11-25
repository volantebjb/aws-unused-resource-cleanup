#!/usr/bin/env bash
# tflint on every Terraform folder, with the pinned tflint from .tools/bin (see
# scripts/install-tools.sh) and the settings in .tflint.hcl. lefthook and check-all.sh call it.
set -euo pipefail

root=$(git rev-parse --show-toplevel)
cd "$root/terraform"
# --recursive needs the config as a full path: it reads it from each module folder
"$root/.tools/bin/tflint" --recursive --config "$root/.tflint.hcl"
