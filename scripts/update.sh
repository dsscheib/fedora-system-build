#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$root/bootstrap.sh"
steps=(dnf flatpak firefox firmware nvim tmux mise)
only=""
yes=false
while (( $# )); do
  case "$1" in
    --only)
      [[ $# -ge 2 && -n $2 ]] || die "--only expects comma-separated update steps."
      only=$2
      shift
      ;;
    -y|--yes) yes=true ;;
    -h|--help)
      printf '%s\n' 'Usage: mise run update -- [--only dnf,flatpak,firefox,firmware,nvim,tmux,mise] [--yes]'
      exit 0
      ;;
    *) die "Unknown update option: $1" ;;
  esac
  shift
done
require_user
require_supported_system
export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$PATH"

step_dnf() {
  # Keep pre-existing unmanaged repositories out of this update.
  /usr/bin/python3 "$root/scripts/doctor.py" --audit-vendors || return
  local -a args=(--repo=fedora --repo=updates --setopt=install_weak_deps=False)
  local repo
  if rpm -q --quiet firefox && rpm -q --quiet openh264; then
    args+=(--repo=fedora-cisco-openh264)
  fi
  for repo in google-chrome vscode claude-code dropbox; do
    [[ ! -f /etc/yum.repos.d/$repo.repo ]] || args+=("--repo=$repo")
  done
  if $yes; then args+=(--assumeyes); fi
  local status=0
  sudo dnf5 "${args[@]}" upgrade || status=$?
  /usr/bin/python3 "$root/scripts/doctor.py" --audit-vendors || return
  return "$status"
}
step_flatpak() {
  command -v flatpak >/dev/null || return 3
  local -a args=()
  if $yes; then args+=(--assumeyes); fi
  flatpak update --user "${args[@]}"
}
step_firefox() {
  [[ -L $HOME/Applications/.firefox-developer-edition/current ]] || return 3
  bash "$root/scripts/ansible_run.sh" role firefox
}
step_firmware() {
  command -v fwupdmgr >/dev/null || return 3
  local status=0
  fwupdmgr get-updates </dev/null || status=$?
  [[ $status == 0 || $status == 2 ]]
}
step_nvim() {
  command -v nvim >/dev/null || return 3
  local config="$HOME/.config/nvim"
  [[ -f $config/lazy-lock.json || -d $HOME/.local/share/nvim/lazy/lazy.nvim ]] || return 3
  if git -C "$config" rev-parse --is-inside-work-tree >/dev/null 2>&1 &&
     [[ -n $(git -C "$config" status --porcelain -- lazy-lock.json) ]]; then
    log_warn "Neovim lazy-lock.json has uncommitted changes; leaving it alone."
    return 3
  fi
  timeout --foreground 10m nvim --headless '+Lazy! sync' +qa
}
step_tmux() {
  local tpm_dir="$HOME/.local/share/tmux/plugins"
  [[ -x $tpm_dir/tpm/bin/update_plugins ]] || return 3
  TMUX_PLUGIN_MANAGER_PATH="$tpm_dir" "$tpm_dir/tpm/bin/update_plugins" all
}
step_mise() {
  command -v mise >/dev/null || return 3
  (cd -- "$HOME" && mise outdated --bump)
}

if [[ -n $only ]]; then
  IFS=, read -r -a selected <<< "$only"
  for item in "${selected[@]}"; do
    case "$item" in
      dnf|flatpak|firefox|firmware|nvim|tmux|mise) ;;
      *) die "Unknown update step: $item" ;;
    esac
  done
  steps=("${selected[@]}")
fi
failed=0
for step in "${steps[@]}"; do
  status=0
  case "$step" in
    dnf) step_dnf || status=$? ;;
    flatpak) step_flatpak || status=$? ;;
    firefox) step_firefox || status=$? ;;
    firmware) step_firmware || status=$? ;;
    nvim) step_nvim || status=$? ;;
    tmux) step_tmux || status=$? ;;
    mise) step_mise || status=$? ;;
  esac
  case "$status" in
    0) log_info "$step completed." ;;
    3) log_info "$step skipped." ;;
    *) log_error "$step failed (status $status)."; failed=1 ;;
  esac
done
exit "$failed"
