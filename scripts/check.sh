#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
shopt -s nullglob
for script in ./*.sh scripts/*.sh tests/*.sh; do bash -n "$script"; done
if command -v shellcheck >/dev/null; then
  shellcheck -x ./*.sh scripts/*.sh tests/*.sh
fi
/usr/bin/python3 -m unittest discover -s tests -v
bash scripts/ansible_run.sh lint
git diff --check
