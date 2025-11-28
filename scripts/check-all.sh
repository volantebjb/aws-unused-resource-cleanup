#!/usr/bin/env bash
# The only gate of this project. Nothing here calls AWS or Slack
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
root=$PWD
export PATH="$root/.tools/bin:$PATH"

step() { printf '\n== %s\n' "$1"; }

need_pinned() { # need_pinned <tool> <version>
  local out
  out=$("$1" --version 2>/dev/null; "$1" version 2>/dev/null || true)
  if ! grep -q "$2" <<<"$out"; then
    echo "$1 $2 not found in .tools/bin. Run scripts/install-tools.sh first." >&2
    echo "(It also installs the tflint AWS rule set.)" >&2
    exit 1
  fi
}
need_pinned gitleaks 8.28.0
need_pinned tflint 0.59.1
tf_version=$(cd terraform && terraform version || true)
if ! grep -q "v1.13.3" <<<"${tf_version%%$'\n'*}"; then
  echo "Terraform 1.13.3 is needed (tfenv install 1.13.3)." >&2
  exit 1
fi

step "Secret scan (gitleaks)"
gitleaks git . --redact --no-banner

step "Python: install the locked tools"
uv sync --locked --quiet

step "Shell check"
git ls-files -z '*.sh' | xargs -0 uv run shellcheck

step "Python: ruff, ty, pytest"
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest -q

step "Terraform: fmt, validate, test, tflint"
(
  cd terraform
  terraform fmt -check -recursive
  terraform init -backend=false -input=false -lockfile=readonly >/dev/null
  terraform validate
  terraform test
)
scripts/tflint.sh

printf '\nAll checks passed.\n'
