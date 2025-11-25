#!/usr/bin/env bash
# Downloads gitleaks and tflint into .tools/bin and checks each file against its SHA-256.
# The hooks use .tools/bin first, never another copy on the PATH
set -euo pipefail

GITLEAKS_VERSION=8.28.0
TFLINT_VERSION=0.59.1

cd "$(git rev-parse --show-toplevel)"
bin="$PWD/.tools/bin"
work="$PWD/.tools/download"
mkdir -p "$bin" "$work"

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64)
    platform=linux exe=""
    gitleaks_file="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
    gitleaks_sha=a65b5253807a68ac0cafa4414031fd740aeb55f54fb7e55f386acb52e6a840eb
    tflint_file=tflint_linux_amd64.zip
    tflint_sha=6108d84282292f11d793dc8038ce08fbc629dcd25324d6f13c63d8100b52e01f
    ;;
  Darwin-arm64)
    platform=macos exe=""
    gitleaks_file="gitleaks_${GITLEAKS_VERSION}_darwin_arm64.tar.gz"
    gitleaks_sha=d942f3ad147250c9edbaab3fed9e482f98d3b59ba10ae97b8d75647e3ade492c
    tflint_file=tflint_darwin_arm64.zip
    tflint_sha=f9981304b30e2b6b9a6f40b9ca02dd23100bd23b0846ccd50f54044c0f24ff7e
    ;;
  MINGW64*-x86_64 | MSYS*-x86_64 | CYGWIN*-x86_64)
    platform=windows exe=".exe"
    gitleaks_file="gitleaks_${GITLEAKS_VERSION}_windows_x64.zip"
    gitleaks_sha=da6458e8864af553807de1c46a7a8eac0880bd6b99ba56288e87e86a45af884f
    tflint_file=tflint_windows_amd64.zip
    tflint_sha=2d92018dd301852069d631a860d447458a1f75fcc66b040926a1ded7647590a9
    ;;
  *)
    echo "No pinned download for $(uname -s) $(uname -m). Add one to this script." >&2
    exit 1
    ;;
esac

# fetch <url> <file> <sha256>: download and check, or stop
fetch() {
  curl -sSfL -o "$work/$2" "$1"
  if ! echo "$3  $work/$2" | sha256sum -c - >/dev/null; then
    echo "Checksum does not match for $2. Stopped." >&2
    exit 1
  fi
}

# unpack <file> <name inside>: copy one file out of a .zip or .tar.gz into .tools/bin
unpack() {
  case "$1" in
    *.zip) unzip -o -q -j "$work/$1" "$2" -d "$bin" ;;
    *.tar.gz) tar -xzf "$work/$1" -C "$bin" "$2" ;;
  esac
  chmod +x "$bin/$2"
}

fetch "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${gitleaks_file}" \
  "$gitleaks_file" "$gitleaks_sha"
unpack "$gitleaks_file" "gitleaks$exe"

fetch "https://github.com/terraform-linters/tflint/releases/download/v${TFLINT_VERSION}/${tflint_file}" \
  "$tflint_file" "$tflint_sha"
unpack "$tflint_file" "tflint$exe"

# tflint's AWS rule set (version in .tflint.hcl). The GitHub token, when gh is logged in,
# avoids the API rate limit for downloads without a login.
if [ -z "${GITHUB_TOKEN:-}" ] && command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
  GITHUB_TOKEN=$(gh auth token)
  export GITHUB_TOKEN
fi
"$bin/tflint$exe" --init --config "$PWD/.tflint.hcl"

echo "Installed in .tools/bin for $platform:"
"$bin/gitleaks$exe" version
"$bin/tflint$exe" --version | head -1
