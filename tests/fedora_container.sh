#!/usr/bin/env bash
# Run only in a disposable Fedora 45 container with the repository bind-mounted
# read-only. Boot, real desktop, authentication and device checks are separate.
set -euo pipefail
[[ $EUID == 0 && ( -f /run/.containerenv || -f /.dockerenv ) ]] || {
  echo 'This fixture creates a user and sudo rule. Run it only in a disposable container.' >&2
  exit 2
}
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
dnf5 -q -y --setopt=install_weak_deps=False install sudo shadow-utils util-linux >/dev/null
if ! id workstation-smoke >/dev/null 2>&1; then
  useradd -m -s /bin/bash workstation-smoke
  printf '%s\n' 'workstation-smoke ALL=(ALL:ALL) NOPASSWD: ALL' > /etc/sudoers.d/workstation-smoke
  chmod 0440 /etc/sudoers.d/workstation-smoke
fi
# shellcheck disable=SC2016
runuser -u workstation-smoke -- bash -e -c '
  set -uo pipefail
  cd -- "$1"
  export PATH="$HOME/.local/bin:$PATH"
  ./bootstrap.sh
  mise run lint
  mise run plan > "$HOME/full-plan.log" 2>&1 || { tail -100 "$HOME/full-plan.log"; exit 1; }
  grep -F "Snapshots unavailable" "$HOME/full-plan.log"
  grep -F "synology:" "$HOME/full-plan.log"
  if mise run apply > "$HOME/full-apply.log" 2>&1; then
    echo "Full apply succeeded despite known required gaps" >&2
    exit 1
  fi
  grep -F "Resolve the items above before applying" "$HOME/full-apply.log"
  [[ ! -e /etc/systemd/journald.conf.d/60-fedora-workstation.conf ]]
  mise run role -- system --check > "$HOME/system-plan.log" 2>&1 || { tail -100 "$HOME/system-plan.log"; exit 1; }
  [[ ! -e /etc/systemd/journald.conf.d/60-fedora-workstation.conf ]]
  mise run role -- system > "$HOME/system-apply.log" 2>&1 || { tail -100 "$HOME/system-apply.log"; exit 1; }
  test -f /etc/systemd/journald.conf.d/60-fedora-workstation.conf
  mise run auth -- --step chezmoi
  mise run role -- system > "$HOME/system-second.log" 2>&1 || { tail -100 "$HOME/system-second.log"; exit 1; }
  grep -E "changed=0 +unreachable=0 +failed=0" "$HOME/system-second.log"
  echo "Fedora container smoke verified: bootstrap, plan, gated full apply, scoped check/apply, credential-free auth, second scoped apply."
' -- "$root"
