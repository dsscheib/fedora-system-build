#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$PATH"
export ANSIBLE_CONFIG="$root/ansible/ansible.cfg"
cd -- "$root/ansible"
mode=${1:-}
if [[ $# -gt 0 ]]; then shift; fi
common=(ansible-playbook -i inventory/hosts.yml playbook.yml)
# Ask for a sudo password only when a live sudo ticket/passwordless path isn't
# already available. Syntax checks and local tag listings never use sudo.
sudo_args=()
sudo_if_needed() {
  if ! sudo -n true 2>/dev/null; then
    sudo_args=(--ask-become-pass)
  fi
}
case "$mode" in
  lint) exec "${common[@]}" --syntax-check "$@" ;;
  tags)
    exec /usr/bin/python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\n".join(sorted({t for r in d["entries"] for t in r["tags"]} - {"bootstrap"} | {"chezmoi","mise","neovim","tmux","systemd_live"})))' \
      "$root/inventory/parity.json" ;;
  plan|apply|role)
    allowed=(--verbose -v -vv -vvv -vvvv --check --diff --ask-become-pass -K)
    scope=()
    if [[ $mode == role ]]; then
      tag=${1:-}
      [[ $tag =~ ^[a-z][a-z0-9_-]*(,[a-z][a-z0-9_-]*)*$ ]] || { echo "Usage: mise run role -- TAG[,TAG] [--check]" >&2; exit 2; }
      known=$("$root/scripts/ansible_run.sh" tags)
      IFS=, read -r -a tags <<< "$tag"
      for item in "${tags[@]}"; do
        if ! grep -Fxq -- "$item" <<< "$known"; then
          echo "Unknown workstation tag: $item" >&2
          exit 2
        fi
      done
      scope=(--tags "$tag")
      shift
    fi
    if [[ ${1:-} == -- ]]; then shift; fi
    for flag in "$@"; do
      matched=false
      for opt in "${allowed[@]}"; do
        [[ $flag != "$opt" ]] || matched=true
      done
      if ! $matched; then
        printf 'Unsupported argument %s. Use role to select tags and local.yml for machine overrides.\n' "$flag" >&2
        exit 2
      fi
    done
    # Check mode still inspects protected boot data when hibernation is opted in.
    sudo_if_needed
    if [[ $mode == plan ]]; then scope+=(--check --diff); fi
    exec "${common[@]}" "${scope[@]}" "${sudo_args[@]}" "$@"
    ;;
  *) echo "Usage: $0 {plan|apply|role TAG|lint|tags}" >&2; exit 2 ;;
esac
