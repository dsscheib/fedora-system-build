#!/usr/bin/env bash
# Bootstrap v2 workstation tooling (DNF5 prerequisites, uv, mise, ansible-core).
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

MISE_VERSION="v2026.12.0"
MISE_URL="https://github.com/jdx/mise/releases/download/v2026.12.0/mise-v2026.12.0-linux-x64"
MISE_SHA256="b917962e5d89fb23b9b7ae313bcae836b8270f52a8627b2c62451bb36db0615c"

UV_VERSION="0.13.12"
UV_URL="https://github.com/astral-sh/uv/releases/download/0.13.12/uv-x86_64-unknown-linux-gnu.tar.gz"
UV_SHA256="0bc2e0afabc7791518b20545e54bc5dec8c401b4063ce4b5060133a73210f8ee"

ANSIBLE_CORE_VERSION="2.22.1"
ANSIBLE_LINT_VERSION="26.11.1"

log_info() { printf '[INFO] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*" >&2; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }
die() { log_error "$*"; exit 1; }

usage() {
  cat <<'EOF'
Usage: ./bootstrap.sh

Bootstraps v2 workstation tooling as your desktop user:
  - DNF5 prerequisites (curl, git, gnupg, python3, age, ...)
  - uv (verified release tarball)
  - mise (verified release binary)
  - ansible-core via uv + required Ansible Galaxy collections
EOF
}

require_user() {
  local uid=${1:-$EUID}
  [[ $uid -ne 0 ]] || {
    log_error "Run as your desktop user, without sudo. Individual system operations use sudo."
    return 1
  }
}

require_supported_system() {
  local os_release=${1:-/etc/os-release}
  local arch=${2:-$(uname -m)}
  local os_id version
  os_id=$(awk -F= '$1 == "ID" {gsub(/"/, "", $2); print $2}' "$os_release") || return
  version=$(awk -F= '$1 == "VERSION_ID" {gsub(/"/, "", $2); print $2}' "$os_release") || return
  [[ "$os_id" == fedora && "$version" == 45 && "$arch" == x86_64 && ! -e /run/ostree-booted ]] || {
    log_error "Supported system: traditional Fedora 45 x86_64; detected $os_id $version $arch."
    return 1
  }
}

verify_sha256() {
  local file=$1 expected=$2 actual
  [[ $expected =~ ^[a-fA-F0-9]{64}$ ]] || { log_error "Missing or invalid SHA-256 for $file"; return 1; }
  actual=$(sha256sum -- "$file") || return
  [[ ${actual%% *} == "${expected,,}" ]] || { log_error "Checksum mismatch: $file"; return 1; }
}

download_verified() {
  local url=$1 destination=$2 expected=$3 partial
  [[ $url == https://* ]] || { log_error "Downloads must use HTTPS: $url"; return 1; }
  mkdir -p -- "$(dirname "$destination")" || return
  partial=$(mktemp "${destination}.download.XXXXXX") || return
  if ! curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fSL --retry 3 --connect-timeout 15 --max-time 600 "$url" -o "$partial"; then
    rm -f -- "$partial"
    return 1
  fi
  if ! verify_sha256 "$partial" "$expected"; then
    rm -f -- "$partial"
    return 1
  fi
  mv -T -- "$partial" "$destination"
}

install_dnf_prereqs() {
  log_info "Installing DNF5 bootstrap prerequisites..."
  sudo -n true 2>/dev/null || sudo -v
  if [[ ! -x /usr/bin/python3 ]]; then
    sudo dnf5 --repo=fedora --repo=updates --setopt=install_weak_deps=False install -y python3
  fi
  local packages
  packages=$(/usr/bin/python3 "$SCRIPT_DIR/scripts/parity.py" bootstrap-packages)
  local -a package_args
  mapfile -t package_args <<< "$packages"
  sudo dnf5 --repo=fedora --repo=updates --setopt=install_weak_deps=False install -y "${package_args[@]}"
}

# Like install_mise: keep a uv that is already the pinned version, leave one
# installed elsewhere (a package manager's) alone, and otherwise install or
# upgrade ~/.local/bin/uv, so bumping UV_VERSION takes effect on rerun.
install_uv() {
  local local_bin="$HOME/.local/bin" uv_bin="" current_uv="" name staged
  if command -v uv >/dev/null; then
    uv_bin=$(command -v uv)
    current_uv=$(uv --version 2>/dev/null | head -n1 || true)
  fi
  if [[ -n $uv_bin && $current_uv =~ (^|[^0-9.])${UV_VERSION//./\\.}([^0-9.]|$) ]]; then
    log_info "uv $UV_VERSION is already installed: $uv_bin"
    return 0
  elif [[ -n $uv_bin && $uv_bin != "$local_bin/uv" ]]; then
    log_info "uv is already installed outside $local_bin, so it is left alone: $uv_bin ($current_uv)"
    return 0
  fi
  log_info "Installing verified uv $UV_VERSION..."
  download_verified "$UV_URL" "$WORK_DIR/uv.tar.gz" "$UV_SHA256" || return
  /usr/bin/python3 "$SCRIPT_DIR/scripts/st_assets.py" tar "$WORK_DIR/uv.tar.gz" "$WORK_DIR/uv" || return
  install -d -m 0755 "$local_bin" || return
  for name in uv uvx; do
    staged=$(mktemp "$local_bin/.$name.XXXXXX") || return
    if ! install -m 0755 "$WORK_DIR/uv/uv-x86_64-unknown-linux-gnu/$name" "$staged" \
        || ! mv -Tf -- "$staged" "$local_bin/$name"; then
      rm -f -- "$staged"
      return 1
    fi
  done
  hash -r
}

install_mise() {
  local local_bin="$HOME/.local/bin"
  local mise_bin="" current_mise="" expected_mise="${MISE_VERSION#v}" staged
  if command -v mise >/dev/null; then
    mise_bin=$(command -v mise)
    current_mise=$(mise --version 2>/dev/null | head -n1 || true)
  fi
  if [[ -n $mise_bin && $current_mise =~ (^|[^0-9.])${expected_mise//./\\.}([^0-9.]|$) ]]; then
    log_info "mise $MISE_VERSION is already installed: $mise_bin"
  elif [[ -n $mise_bin && $mise_bin != "$local_bin/mise" ]]; then
    log_info "mise is already installed outside $local_bin: $mise_bin"
  else
    log_info "Installing verified mise $MISE_VERSION..."
    download_verified "$MISE_URL" "$WORK_DIR/mise" "$MISE_SHA256" || return
    install -d -m 0755 "$local_bin" || return
    staged=$(mktemp "$local_bin/.mise.XXXXXX") || return
    if ! install -m 0755 "$WORK_DIR/mise" "$staged" || ! mv -Tf -- "$staged" "$local_bin/mise"; then
      rm -f -- "$staged"
      return 1
    fi
  fi
  hash -r
}

install_ansible() {
  local current_core="" current_lint=""
  if command -v ansible-playbook >/dev/null; then
    current_core=$(ansible-playbook --version 2>/dev/null | head -n1 || true)
  fi
  if [[ $current_core == *"[core $ANSIBLE_CORE_VERSION]"* ]]; then
    log_info "ansible-core $ANSIBLE_CORE_VERSION is already installed: $(command -v ansible-playbook)"
  else
    log_info "Installing pinned ansible-core $ANSIBLE_CORE_VERSION via uv..."
    uv tool install --force --with-executables-from ansible-core "ansible-core==${ANSIBLE_CORE_VERSION}"
    hash -r
  fi
  if command -v ansible-lint >/dev/null; then
    # Strip colors: ansible-lint colors its version line even when piped.
    current_lint=$(ansible-lint --version 2>/dev/null | head -n1 | sed 's/\x1b\[[0-9;]*m//g' || true)
  fi
  # ansible-lint runs in its own venv with its own ansible-core: pin that one too,
  # or lint checks against whatever ansible-core PyPI has today.
  if [[ $current_lint =~ (^|[^0-9.])${ANSIBLE_LINT_VERSION//./\\.}([^0-9.]|$) \
        && $current_lint == *"ansible-core:${ANSIBLE_CORE_VERSION} "* ]]; then
    log_info "ansible-lint $ANSIBLE_LINT_VERSION (ansible-core $ANSIBLE_CORE_VERSION) is already installed: $(command -v ansible-lint)"
  else
    log_info "Installing pinned ansible-lint $ANSIBLE_LINT_VERSION with ansible-core $ANSIBLE_CORE_VERSION via uv..."
    uv tool install --force "ansible-lint==${ANSIBLE_LINT_VERSION}" --with "ansible-core==${ANSIBLE_CORE_VERSION}"
    hash -r
  fi
  log_info "Installing Ansible Galaxy collections..."
  ansible-galaxy collection install -r "$SCRIPT_DIR/ansible/requirements.yml"
}

trust_mise_config() {
  mise trust "$SCRIPT_DIR/mise.toml"
}

main() {
  case ${1:-} in
    -h|--help) usage; return 0 ;;
    '') [[ $# -eq 0 ]] || { usage >&2; die "Unexpected empty argument."; } ;;
    *) usage >&2; die "Unknown argument: $1" ;;
  esac

  require_user "$EUID"
  require_supported_system /etc/os-release "$(uname -m)"

  WORK_DIR=$(mktemp -d -t fedora-bootstrap.XXXXXX) || die "Failed to create workspace."
  chmod 0700 "$WORK_DIR"
  trap 'rm -rf -- "$WORK_DIR"' EXIT

  mkdir -p "$HOME/.local/bin"
  export PATH="$HOME/.local/bin:$PATH"

  install_dnf_prereqs
  install_uv
  install_mise
  install_ansible
  trust_mise_config

  log_info "Bootstrap complete."
  log_info "Next steps:"
  log_info "  mise run plan   # Dry-run Ansible playbook (--check --diff)"
  log_info "  mise run apply  # Converge workstation configuration"
  log_info "  mise run auth   # Interactive GitHub & Google Drive sign-in"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
