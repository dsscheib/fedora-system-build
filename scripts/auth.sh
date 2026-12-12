#!/usr/bin/env bash
# Interactive workstation authentication: GitHub CLI, Chezmoi dotfiles, rclone Google Drive, and Herdr hooks.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)
GDRIVE_REMOTE="gdrive"

log_info() { printf '[INFO] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*" >&2; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }
die() { log_error "$*"; exit 1; }

usage() {
  cat <<'EOF'
Usage: ./scripts/auth.sh [--step <all|github|chezmoi|gdrive|herdr>]

Runs interactive authentication and initial sync steps:
  github   Authenticate GitHub CLI with workflow scope
  chezmoi  Initialize or apply private Chezmoi dotfiles
  gdrive   Configure Google Drive rclone remote and initial bisync baseline
  herdr    Re-sync Herdr agent integrations for installed CLIs
EOF
}

local_var() {
  local key=$1 local_file="${ANSIBLE_LOCAL_VARS:-$REPO_ROOT/ansible/group_vars/all/local.yml}"
  [[ -f $local_file ]] || return 0
  /usr/bin/python3 - "$local_file" "$key" <<'PY'
import sys
import yaml

data = yaml.safe_load(open(sys.argv[1], encoding='utf-8').read()) or {}
val = data.get(sys.argv[2], '')
if isinstance(val, str):
    print(val)
PY
}

# Print a value from ansible/group_vars/all/00-defaults.yml.
default_var() {
  /usr/bin/python3 - "$REPO_ROOT/ansible/group_vars/all/00-defaults.yml" "$1" <<'PY'
import sys
import yaml

val = (yaml.safe_load(open(sys.argv[1], encoding='utf-8').read()) or {}).get(sys.argv[2], '')
if isinstance(val, str):
    print(val)
PY
}

auth_github() {
  if ! command -v gh >/dev/null; then
    log_warn "GitHub CLI (gh) is not installed; skipping GitHub sign-in."
    return 0
  fi
  if gh auth status --hostname github.com >/dev/null 2>&1; then
    log_info "GitHub CLI is already authenticated."
    return 0
  fi
  if [[ ! -t 0 || ! -t 1 ]]; then
    log_warn "Non-interactive shell; run 'gh auth login --hostname github.com --git-protocol https --scopes workflow --web' in a terminal."
    return 1
  fi
  log_info "Complete GitHub sign-in in the browser or with the device code."
  gh auth login --hostname github.com --git-protocol https --scopes workflow --web
}

# Print the GitHub CLI's token (or an existing GITHUB_TOKEN), if any.
github_token() {
  if [[ -n ${GITHUB_TOKEN:-} ]]; then
    printf '%s' "$GITHUB_TOKEN"
  elif command -v gh >/dev/null; then
    gh auth token --hostname github.com 2>/dev/null || true
  fi
}

auth_chezmoi() {
  local -a chezmoi_cmd
  # Chezmoi's install hook runs `mise install`, which calls the GitHub API for
  # many tools; anonymous calls are limited to 60 an hour. Pass the GitHub CLI
  # token as MISE_GITHUB_TOKEN, which only Mise reads (git, gh, npm and other
  # tools in Chezmoi's hooks don't), for this function only (environment, never
  # argv). The private clone itself authenticates through gh's credential helper.
  local token
  token=$(github_token)
  if [[ -n $token ]]; then
    local -x MISE_GITHUB_TOKEN=$token
  fi
  if command -v chezmoi >/dev/null; then
    chezmoi_cmd=(chezmoi)
  elif command -v mise >/dev/null; then
    # Before the dotfiles exist nothing pins Chezmoi, and it runs with the GitHub token
    # in its environment: run the version this repo pins, never whatever is newest.
    local version
    version=$(default_var chezmoi_bootstrap_version)
    [[ $version =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "chezmoi_bootstrap_version is missing or invalid in 00-defaults.yml."
    chezmoi_cmd=(mise exec "chezmoi@${version#v}" -- chezmoi)
  else
    log_info "Neither chezmoi nor mise is installed yet; skipping Chezmoi step."
    return 0
  fi
  local source_dir="$HOME/.local/share/chezmoi" repo
  if [[ -d "$source_dir/.git" ]]; then
    log_info "Applying existing Chezmoi dotfiles..."
    "${chezmoi_cmd[@]}" apply
    return 0
  fi
  repo=${DOTFILES_REPO:-$(local_var dotfiles_repo)}
  if [[ -z $repo || $repo == *your-username* ]]; then
    log_info "dotfiles_repo is unset; skipping Chezmoi init."
    return 0
  fi
  log_info "Initializing Chezmoi from $repo..."
  if command -v gh >/dev/null && gh auth status --hostname github.com >/dev/null 2>&1; then
    local index=${GIT_CONFIG_COUNT:-0}
    # Quoted `"NAME_$i=value"` words before a command are not assignments (bash
    # runs them as the command name), so export the computed names with local -x.
    local -x GIT_CONFIG_COUNT=$((index + 1))
    local -x "GIT_CONFIG_KEY_$index=credential.https://github.com.helper"
    local -x "GIT_CONFIG_VALUE_$index=!gh auth git-credential"
    "${chezmoi_cmd[@]}" init --apply "$repo"
  else
    "${chezmoi_cmd[@]}" init --apply "$repo"
  fi
}

load_gdrive_oauth_env() {
  local env_file="${GDRIVE_OAUTH_ENV:-$HOME/.config/rclone/gdrive-oauth.env}" mode key value pid
  if [[ -f $env_file ]]; then
    mode=$(stat -c %a -- "$env_file")
    (( (8#$mode & 8#077) == 0 )) || {
      log_error "$env_file holds OAuth secrets but is readable by others (mode $mode); run: chmod 600 $env_file"
      return 1
    }
    while IFS= read -r -d '' key && IFS= read -r -d '' value; do
      printf -v "$key" '%s' "$value"
    done < <(python3 - "$env_file" <<'PY'
import re
import sys

path = sys.argv[1]
with open(path, encoding='utf-8') as handle:
    for lineno, raw in enumerate(handle, 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].lstrip()
        key, sep, value = line.partition('=')
        key = key.strip()
        value = value.strip()
        if not sep or not re.fullmatch(r'GDRIVE_[A-Z0-9_]+', key):
            raise SystemExit(f'{path}:{lineno}: invalid OAuth env assignment (expected GDRIVE_*=VALUE)')
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        sys.stdout.buffer.write(key.encode('utf-8') + b'\0' + value.encode('utf-8') + b'\0')
PY
    )
    pid=$!
    wait "$pid" || return
  fi
}

gdrive_filters_file() {
  local candidate="${GDRIVE_FILTERS_FILE:-$HOME/.config/rclone/gdrive-filters.txt}"
  if [[ -n ${GDRIVE_FILTERS_FILE:-} && ! -f $GDRIVE_FILTERS_FILE ]]; then
    log_error "GDRIVE_FILTERS_FILE does not exist: $GDRIVE_FILTERS_FILE"
    return 1
  fi
  [[ -f $candidate ]] || return 0
  realpath -- "$candidate"
}

# The Drive account's root folder ID (the shared parent of its top-level files), which
# identifies the account itself; "unknown" when it can't be read (an empty Drive, say).
# Read once per run.
GDRIVE_ROOT_ID=""
gdrive_root_id() {
  if [[ -z $GDRIVE_ROOT_ID ]]; then
    GDRIVE_ROOT_ID=$(rclone backend query "$GDRIVE_REMOTE:" "'root' in parents and trashed = false" 2>/dev/null \
      | python3 -I -c '
import json, sys
try:
    parents = {p for item in json.load(sys.stdin) for p in item.get("parents", [])}
except ValueError:
    parents = set()
print(parents.pop() if len(parents) == 1 else "unknown")' 2>/dev/null) || GDRIVE_ROOT_ID=unknown
    GDRIVE_ROOT_ID=${GDRIVE_ROOT_ID:-unknown}
  fi
  printf '%s\n' "$GDRIVE_ROOT_ID"
}

gdrive_baseline_id() {
  local filters digest=none conf local_dir="${GDRIVE_LOCAL_DIR:-$HOME/GoogleDrive}"
  filters=$(gdrive_filters_file) || return
  if [[ -n $filters ]]; then
    digest=$(sha256sum -- "$filters" | cut -d' ' -f1) || return
  fi
  # Bound to the config file and OAuth client too: another config with the same
  # remote name (or another client) gets a new baseline, never this one.
  conf=$(rclone_config_path) || return
  printf '%s %s filters=%s config=%s client=%s root=%s\n' "$GDRIVE_REMOTE:${GDRIVE_REMOTE_PATH:-}" "$local_dir" \
    "$digest" "$(realpath -m -- "$conf")" "${GDRIVE_CLIENT_ID:-}" "$(gdrive_root_id)"
}

gdrive_bisync_args() {
  local filters local_dir="${GDRIVE_LOCAL_DIR:-$HOME/GoogleDrive}"
  filters=$(gdrive_filters_file) || return
  printf '%s\n' bisync "$GDRIVE_REMOTE:${GDRIVE_REMOTE_PATH:-}" "$local_dir" \
    --create-empty-src-dirs --resilient --recover --max-lock 2m \
    --conflict-resolve newer --drive-skip-gdocs --verbose
  [[ -z $filters ]] || printf '%s\n' --filters-file "$filters"
}

rclone_config_path() {
  local out first_line path
  if command -v rclone >/dev/null 2>&1; then
    if out=$(rclone config file </dev/null 2>/dev/null); then
      first_line=${out%%$'\n'*}
      path=$(printf '%s\n' "$out" | awk 'NF { line = $0 } END { print line }')
      if [[ $first_line == "Configuration file "* && -n $path && $path != "$first_line" ]]; then
        printf '%s\n' "$path"
        return 0
      fi
    fi
  fi
  printf '%s\n' "${RCLONE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rclone/rclone.conf}"
}

write_gdrive_rclone_config() {
  local conf_path
  conf_path=$(rclone_config_path) || return
  GDRIVE_CLIENT_ID="$GDRIVE_CLIENT_ID" \
    GDRIVE_CLIENT_SECRET="$GDRIVE_CLIENT_SECRET" \
    GDRIVE_REMOTE="$GDRIVE_REMOTE" \
    RCLONE_CONF_PATH="$conf_path" \
    PYTHONPATH="$REPO_ROOT/scripts${PYTHONPATH:+:$PYTHONPATH}" \
    python3 - <<'PY'
import configparser
import io
import os
from pathlib import Path
from st_assets import atomic_text

path = Path(os.environ['RCLONE_CONF_PATH'])
if path.is_symlink():
    raise SystemExit(f'Refusing to write symlinked rclone config: {path}')
if path.exists() and not path.is_file():
    raise SystemExit(f'Refusing to write non-regular rclone config: {path}')
remote = os.environ['GDRIVE_REMOTE']
cfg = configparser.RawConfigParser()
cfg.optionxform = str
if path.exists():
    try:
        with path.open('r', encoding='utf-8') as handle:
            cfg.read_file(handle)
    except (OSError, UnicodeDecodeError, configparser.Error) as exc:
        raise SystemExit(f'Refusing to overwrite unreadable or unparseable rclone config {path}: {exc}') from exc
if not cfg.has_section(remote):
    cfg.add_section(remote)
cfg.set(remote, 'type', 'drive')
cfg.set(remote, 'scope', 'drive')
cfg.set(remote, 'client_id', os.environ['GDRIVE_CLIENT_ID'])
cfg.set(remote, 'client_secret', os.environ['GDRIVE_CLIENT_SECRET'])
cfg.remove_option(remote, 'token')
buf = io.StringIO()
cfg.write(buf)
atomic_text(path, buf.getvalue(), 0o600)
PY
}

gdrive_marker_path() {
  printf '%s\n' "${XDG_STATE_HOME:-$HOME/.local/state}/fedora-workstation/gdrive-bisync-initialized"
}

# Print each way these settings differ from what the installed sync service runs:
# its ExecStart is the authority (remote and folder, local folder, filters file,
# rclone config). A baseline made with other settings would describe folders the
# timer doesn't sync.
gdrive_timer_mismatches() {
  local unit filters conf props
  unit=$(systemctl --user cat rclone-gdrive-bisync.service 2>/dev/null) || {
    printf "couldn't read rclone-gdrive-bisync.service\n"
    return 0
  }
  # The unit file must be what systemd has loaded, and nothing in the unit may
  # change rclone's settings from the environment (that can't be checked here).
  props=$(systemctl --user show -p NeedDaemonReload,Environment,EnvironmentFiles,UnsetEnvironment rclone-gdrive-bisync.service 2>/dev/null) || {
    printf "couldn't read rclone-gdrive-bisync.service's settings\n"
    return 0
  }
  [[ $props != *NeedDaemonReload=yes* ]] || printf 'the sync service changed on disk; run: systemctl --user daemon-reload\n'
  if [[ $props == *RCLONE_* || $props == *XDG_CONFIG_HOME=* || $props =~ (^|[[:space:]=])HOME= ]] \
      || grep -Eq '^(EnvironmentFiles|UnsetEnvironment)=.+' <<<"$props"; then
    printf 'the sync service sets rclone options in its environment, which this check cannot follow\n'
  fi
  # The service's default rclone config comes from the systemd user manager's
  # environment, not this shell's.
  local manager_env manager_config
  manager_env=$(systemctl --user show-environment 2>/dev/null) || {
    printf "couldn't read the systemd user manager's environment\n"
    return 0
  }
  if grep -q '^RCLONE_' <<<"$manager_env"; then
    printf "the systemd user manager sets rclone options, which this check cannot follow\n"
  fi
  manager_config=$(sed -n 's/^XDG_CONFIG_HOME=//p' <<<"$manager_env")
  manager_config=${manager_config:-$(sed -n 's/^HOME=//p' <<<"$manager_env")/.config}
  filters=$(gdrive_filters_file) || return
  conf=$(rclone_config_path) || return
  UNIT=$unit REMOTE="$GDRIVE_REMOTE:${GDRIVE_REMOTE_PATH:-}" LOCAL="${GDRIVE_LOCAL_DIR:-$HOME/GoogleDrive}" \
    FILTERS="$filters" CONF="$conf" DEFAULT_CONF="$manager_config/rclone/rclone.conf" \
    python3 -I - <<'PY'
import os
import shlex

def real(path):
    return os.path.realpath(path) if path else ''

lines = [line for line in os.environ['UNIT'].splitlines() if line.startswith('ExecStart=')]
if len(lines) != 1:
    raise SystemExit(print('the sync service has no single ExecStart line') or 0)
words = shlex.split(lines[0].removeprefix('ExecStart='))
if 'bisync' not in words or len(words) < words.index('bisync') + 3:
    raise SystemExit(print("the sync service doesn't run rclone bisync") or 0)
i = words.index('bisync')
remote, local = words[i + 1], words[i + 2]
flags = {}
for word, following in zip(words, words[1:] + ['']):
    if word.startswith('--') and '=' in word:  # --config=PATH
        name, _, value = word.partition('=')
        flags[name] = value
    elif word.startswith('--'):                # --config PATH
        flags.setdefault(word, following)
unit_filters = flags.get('--filters-file', '')
unit_conf = flags.get('--config', os.environ['DEFAULT_CONF'])
if remote != os.environ['REMOTE']:
    print(f'Drive folder is {os.environ["REMOTE"]}, the timer syncs {remote}')
if real(local) != real(os.environ['LOCAL']):
    print(f'local folder is {os.environ["LOCAL"]}, the timer syncs {local}')
if real(unit_filters) != real(os.environ['FILTERS']):
    print(f'filters file is {os.environ["FILTERS"] or "none"}, the timer uses {unit_filters or "none"}')
if unit_filters and not os.path.isfile(unit_filters):
    print(f'the timer needs {unit_filters}, which does not exist')
if real(unit_conf) != real(os.environ['CONF']):
    print(f'rclone config is {os.environ["CONF"]}, the timer uses {unit_conf}')
PY
}

# Print one field of the Google Drive remote from rclone's config ("" if unset).
gdrive_remote_field() {
  rclone config dump | jq -r --arg remote "$GDRIVE_REMOTE" --arg field "$1" '.[$remote][$field] // ""'
}

# Whether a user unit is definitely stopped: its real state is inactive or failed,
# or it doesn't exist. Anything else, including systemctl failing, isn't stopped.
gdrive_unit_stopped() {
  local state
  state=$(systemctl --user show -p LoadState,ActiveState "$1" 2>/dev/null) || return 1
  [[ $state == *LoadState=not-found* ]] && return 0
  [[ $state == *ActiveState=inactive* || $state == *ActiveState=failed* ]]
}

# Stop the sync timer and any sync already running, and confirm both stopped.
stop_gdrive_sync() {
  systemctl --user disable --now rclone-gdrive-bisync.timer >/dev/null 2>&1 || true
  systemctl --user stop rclone-gdrive-bisync.service >/dev/null 2>&1 || true
  if ! gdrive_unit_stopped rclone-gdrive-bisync.service || ! gdrive_unit_stopped rclone-gdrive-bisync.timer; then
    log_error "Couldn't confirm the Google Drive sync stopped, so nothing was changed. Stop it with: systemctl --user disable --now rclone-gdrive-bisync.timer && systemctl --user stop rclone-gdrive-bisync.service"
    return 1
  fi
}

# Whether rclone.conf at $1 differs from what was staged (hash $2; empty when there was
# no file), or is no longer a regular file.
gdrive_conf_changed() {
  local path=$1 before=$2
  [[ -L $path || ( -e $path && ! -f $path ) ]] && return 0
  if [[ -n $before ]]; then
    [[ ! -f $path || $(sha256sum < "$path") != "$before" ]]
  else
    [[ -e $path ]]
  fi
}

# Put the sync timer back as it was: enabled ($1) and running ($2) are separate.
restore_gdrive_timer() {
  local ok=1
  [[ -z $1 ]] || systemctl --user enable rclone-gdrive-bisync.timer >/dev/null 2>&1 || ok=""
  [[ -z $2 ]] || systemctl --user start rclone-gdrive-bisync.timer >/dev/null 2>&1 || ok=""
  [[ -n $ok ]] || log_warn "Couldn't put the Google Drive sync timer back; check: systemctl --user status rclone-gdrive-bisync.timer"
  [[ -n $2 ]] || log_info "The Google Drive sync timer stays stopped, as it was before."
}

GDRIVE_STAGED=""
remove_gdrive_staged() {
  [[ -z $GDRIVE_STAGED ]] || rm -f -- "$GDRIVE_STAGED"
  GDRIVE_STAGED=""
}

switch_or_create_gdrive_remote() {
  local current="" conf_path before=""
  if rclone listremotes | grep -Fxq "$GDRIVE_REMOTE:"; then
    current=$(gdrive_remote_field client_id) || return
    # Signed in with this client. A remote with no token is a sign-in that never
    # finished (closed browser tab), and a different secret means it was rotated.
    if [[ $current == "$GDRIVE_CLIENT_ID" && $(gdrive_remote_field client_secret) == "$GDRIVE_CLIENT_SECRET" \
          && -n $(gdrive_remote_field token) ]]; then
      return 0
    fi
  fi
  if [[ ! -t 0 || ! -t 1 ]]; then
    log_warn "Google Drive needs signing in. Run 'mise run auth -- --step gdrive' in a terminal."
    return 1
  fi
  conf_path=$(rclone_config_path) || return
  if [[ -L $conf_path || ( -e $conf_path && ! -f $conf_path ) ]]; then
    log_error "Refusing to replace $conf_path: it is a symlink or not a regular file."
    return 1
  fi
  if [[ -n $current && $current != "$GDRIVE_CLIENT_ID" ]]; then
    log_info "Updating the $GDRIVE_REMOTE OAuth client."
  elif [[ -n $current ]]; then
    log_info "The last Google Drive sign-in didn't finish, or the client changed; signing in again."
  fi
  log_info "Complete Google Drive sign-in in the browser."
  # Sign in against a private copy. The real config, and the sync timer using it,
  # stay untouched until sign-in succeeds; a cancelled or failed sign-in (even
  # Ctrl-C) changes nothing and leaves no copy of your credentials behind.
  mkdir -p -- "${conf_path%/*}" || return
  GDRIVE_STAGED=$(mktemp "${conf_path%/*}/.rclone.conf.sign-in.XXXXXX") || return
  trap remove_gdrive_staged EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [[ -f $conf_path ]]; then
    cp -- "$conf_path" "$GDRIVE_STAGED" || return
    before=$(sha256sum < "$GDRIVE_STAGED")  # The bytes actually staged.
  fi
  chmod 600 -- "$GDRIVE_STAGED" || return
  if RCLONE_CONFIG=$GDRIVE_STAGED write_gdrive_rclone_config \
      && RCLONE_CONFIG=$GDRIVE_STAGED rclone config reconnect "$GDRIVE_REMOTE:" \
      && [[ -n $(RCLONE_CONFIG=$GDRIVE_STAGED gdrive_remote_field token) ]]; then
    # A sync still running would write tokens back to the old config: stop it first,
    # then check nothing changed the live file since it was copied (another remote's
    # token refresh, an edit) or replaced it with something that isn't a file.
    local timer_was_enabled="" timer_was_active=""
    systemctl --user is-enabled --quiet rclone-gdrive-bisync.timer 2>/dev/null && timer_was_enabled=1
    gdrive_unit_stopped rclone-gdrive-bisync.timer || timer_was_active=1
    if gdrive_conf_changed "$conf_path" "$before"; then
      # Checked before stopping anything, so a token refresh during sign-in leaves the sync running.
      log_error "$conf_path changed while you were signing in, so it was left as it is. Run this again."
    elif ! stop_gdrive_sync; then
      :
    elif gdrive_conf_changed "$conf_path" "$before"; then
      log_error "$conf_path changed while you were signing in, so it was left as it is. Run this again."
      # The old config and baseline are untouched, so put the sync back exactly as it was.
      restore_gdrive_timer "$timer_was_enabled" "$timer_was_active"
    # rclone can't say which Google account this is, so the old sync baseline must
    # be gone before the new sign-in is live; the next step asks before a resync.
    elif rm -f -- "$(gdrive_marker_path)" && [[ ! -e $(gdrive_marker_path) ]] \
        && mv -T -f -- "$GDRIVE_STAGED" "$conf_path"; then
      GDRIVE_STAGED=""
      trap - EXIT INT TERM
      return 0
    fi
  else
    log_error "Google Drive sign-in didn't finish, so your rclone settings weren't changed. Run this again to retry."
  fi
  remove_gdrive_staged
  trap - EXIT INT TERM
  return 1
}

# Use the folder and remote path that the dotfiles' bisync timer uses (Chezmoi
# data `gdrive_local_dir` / `gdrive_remote_path`), so the first --resync and
# the timer agree. Variables already set (environment or gdrive-oauth.env) win.
load_gdrive_chezmoi_paths() {
  [[ -z ${GDRIVE_LOCAL_DIR+x} || -z ${GDRIVE_REMOTE_PATH+x} ]] || return 0
  command -v chezmoi >/dev/null || return 0
  local data line key value
  data=$(chezmoi data --format json 2>/dev/null) || return 0
  while IFS= read -r line; do
    key=${line%%=*} value=${line#*=}
    case $key in
      GDRIVE_LOCAL_DIR) [[ -n ${GDRIVE_LOCAL_DIR+x} || -z $value ]] || GDRIVE_LOCAL_DIR=$value ;;
      GDRIVE_REMOTE_PATH) [[ -n ${GDRIVE_REMOTE_PATH+x} ]] || GDRIVE_REMOTE_PATH=$value ;;
    esac
  done < <(python3 -I -c '
import json, sys
data = json.load(sys.stdin)
for key, name in (("gdrive_local_dir", "GDRIVE_LOCAL_DIR"), ("gdrive_remote_path", "GDRIVE_REMOTE_PATH")):
    value = data.get(key)
    if isinstance(value, str) and "\n" not in value:
        print(f"{name}={value}")
' <<<"$data" 2>/dev/null)
}

auth_gdrive() {
  if ! command -v rclone >/dev/null; then
    log_info "rclone is not installed yet; skipping Google Drive auth."
    return 0
  fi
  load_gdrive_oauth_env || return
  load_gdrive_chezmoi_paths
  if [[ -z ${GDRIVE_CLIENT_ID:-} || -z ${GDRIVE_CLIENT_SECRET:-} ]]; then
    log_info "GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET not configured; skipping Google Drive auth."
    return 0
  fi
  # Catch a placeholder before the browser does ("The OAuth client was not found").
  if [[ $GDRIVE_CLIENT_ID != *.apps.googleusercontent.com ]]; then
    log_error "GDRIVE_CLIENT_ID isn't a Google OAuth client ID (those end in .apps.googleusercontent.com); check ${GDRIVE_OAUTH_ENV:-~/.config/rclone/gdrive-oauth.env} for a placeholder."
    return 1
  fi

  local local_dir="${GDRIVE_LOCAL_DIR:-$HOME/GoogleDrive}"
  local marker state baseline filters answer unit_files timer_unit="" mismatches lock_fd
  marker=$(gdrive_marker_path)
  state=${marker%/*}

  # Check the settings first: a mismatch must stop before any sign-in or change.
  unit_files=$(systemctl --user list-unit-files rclone-gdrive-bisync.timer --no-legend 2>/dev/null || true)
  grep -Eq '^rclone-gdrive-bisync\.timer([[:space:]]|$)' <<<"$unit_files" && timer_unit=1
  if [[ -n $timer_unit ]]; then
    mismatches=$(gdrive_timer_mismatches) || return
    if [[ -n $mismatches ]]; then
      log_error "These Google Drive settings don't match what the sync timer uses, so nothing was changed:"
      printf '  - %s\n' "${mismatches//$'\n'/$'\n'  - }" >&2
      log_error "Unset the GDRIVE_* (or RCLONE_CONFIG) overrides above, or change the sync service (gdrive_* in your Chezmoi data), then run this again."
      return 1
    fi
  fi

  mkdir -p "$local_dir" || return
  switch_or_create_gdrive_remote || return
  baseline=$(gdrive_baseline_id) || return

  # Serialize: two auth runs must never share the approved-filters snapshot or race a resync.
  mkdir -p "$state" || return
  exec {lock_fd}>"$state/gdrive-auth.lock" || return
  flock -n "$lock_fd" || { log_error "Another Google Drive setup is already running; let it finish first."; return 1; }
  # A baseline whose Drive account can't be identified is never reused.
  if [[ ! -f $marker || $(<"$marker") != "$baseline" || $baseline == *" root=unknown"* ]]; then
    # Ask before touching the sync: refusing or declining changes nothing.
    if [[ ! -t 0 || ! -t 1 ]] && [[ ${GDRIVE_RESYNC_CONFIRMED:-} != 1 ]]; then
      log_warn "Google Drive needs a full two-way sync (rclone bisync --resync) first, which can change files on this computer and in Drive. Run 'mise run auth -- --step gdrive' in a terminal to review and confirm it."
      return 1
    fi
    if [[ -t 0 && -t 1 ]]; then
      filters=$(gdrive_filters_file) || return
      log_info "Google Drive folder: $GDRIVE_REMOTE:${GDRIVE_REMOTE_PATH:-(all of My Drive)}"
      log_info "Local folder: $local_dir"
      log_info "Filters: ${filters:-none (everything in the Drive folder syncs)}"
      read -r -p 'Run the full Google Drive sync with these settings? [y/N] ' answer || return
      [[ $answer == [yY]* ]] || { log_warn "Google Drive resync skipped; the sync timer stays as it was."; return 0; }
    fi
    # Sync exactly what was approved: freeze the arguments now, and refuse if the
    # filters file (or its absence) changes before the resync starts.
    local -a args
    mapfile -t args < <(gdrive_bisync_args) || return
    # Check before stopping anything (an edit while the question was open leaves the
    # sync running), and again after (an edit during the stop).
    if [[ $(gdrive_baseline_id) != "$baseline" ]]; then
      log_error "The Google Drive filters changed while you were answering, so nothing was synced. Run this again."
      return 1
    fi
    # A sync already running would race the resync for bisync's lock.
    stop_gdrive_sync || return
    if [[ $(gdrive_baseline_id) != "$baseline" ]]; then
      log_error "The Google Drive filters changed before the sync started, so nothing was synced; the sync timer is left stopped until you run this again."
      return 1
    fi
    # Resync from a private copy of exactly the approved filter bytes, so an edit after
    # approval can't widen what this two-way sync touches. bisync records the filters'
    # MD5 in <filters-file>.md5; copying that next to the real file afterwards lets the
    # timer (which uses the real file) carry on, and still stop if the real file differs.
    local i approved="" approved_dir="" approved_digest real_filters=""
    for i in "${!args[@]}"; do
      if [[ ${args[i]} == --filters-file ]]; then
        real_filters=${args[i + 1]}
        approved_dir=$(mktemp -d "$state/approved-filters.XXXXXX") || return
        approved="$approved_dir/filters"
        cp -- "$real_filters" "$approved" || { rm -rf -- "$approved_dir"; return 1; }
        approved_digest=$(sha256sum -- "$approved" | cut -d' ' -f1) || { rm -rf -- "$approved_dir"; return 1; }
        if [[ $baseline != *" filters=$approved_digest "* ]]; then
          rm -rf -- "$approved_dir"
          log_error "The Google Drive filters changed before the sync started, so nothing was synced; the sync timer is left stopped until you run this again."
          return 1
        fi
        args[i + 1]=$approved
      fi
    done
    # Approved with filters but none to pass (the file vanished meanwhile): never sync unfiltered.
    if [[ $baseline != *" filters=none "* && -z $approved ]]; then
      log_error "The approved Google Drive filters are missing, so nothing was synced; the sync timer is left stopped until you run this again."
      return 1
    fi
    log_info "Running initial rclone bisync --resync..."
    if ! rclone "${args[@]}" --resync --resync-mode newer; then
      [[ -z $approved_dir ]] || rm -rf -- "$approved_dir"
      return 1
    fi
    if [[ -n $approved ]]; then
      local copied=1
      cp -- "$approved.md5" "$real_filters.md5" || copied=""
      rm -rf -- "$approved_dir"
      [[ -n $copied ]] || return 1
    fi
    mkdir -p "$state" || return
    printf '%s\n' "$baseline" > "$marker" || return
  fi

  if [[ -n $timer_unit ]]; then
    systemctl --user enable --now rclone-gdrive-bisync.timer \
      || log_warn "Could not enable rclone-gdrive-bisync.timer."
  fi
  log_info "Google Drive remote is configured for $local_dir."
}

auth_herdr() {
  if ! command -v herdr >/dev/null; then
    return 0
  fi
  local entry cli target
  for entry in claude:claude codex:codex copilot:copilot agy:antigravity-cli; do
    cli=${entry%%:*}
    target=${entry#*:}
    command -v "$cli" >/dev/null || continue
    herdr integration install "$target" </dev/null || log_warn "Herdr $target integration reported an issue."
  done
}

main() {
  local step="all"
  while (( $# > 0 )); do
    case "$1" in
      --step)
        [[ $# -ge 2 && -n $2 ]] || die "Usage: $0 [--step <all|github|chezmoi|gdrive|herdr>]"
        step=$2
        shift 2
        ;;
      -h|--help)
        usage
        return 0
        ;;
      *)
        die "Unknown argument: $1"
        ;;
    esac
  done

  export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$PATH"
  case "$step" in
    all)
      auth_github
      auth_chezmoi
      auth_gdrive
      auth_herdr
      log_info "Sign in separately to AI CLIs as needed: agy, claude, codex, copilot (and ':Copilot auth' in Neovim)."
      ;;
    github) auth_github ;;
    chezmoi) auth_chezmoi ;;
    gdrive) auth_gdrive ;;
    herdr) auth_herdr ;;
    *) die "Unknown step: $step (expected all, github, chezmoi, gdrive, or herdr)" ;;
  esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
