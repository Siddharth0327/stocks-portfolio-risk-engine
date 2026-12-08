#!/usr/bin/env bash
# Install the risk engine's systemd user units.
#
#   deploy/systemd/install.sh                 # copy units, create the env file, reload systemd
#   deploy/systemd/install.sh --enable        # ...and start everything now and at every boot
#   deploy/systemd/install.sh --venv /opt/risk/.venv
#
# The units in this folder assume the repository at ~/risk with its virtualenv at
# ~/risk/.venv. This script rewrites those paths to the actual ones while copying.
# Nothing here needs root, except `loginctl enable-linger`, which may ask for a password.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
venv="$repo/.venv"
enable=0
unit_dir="${SYSTEMD_USER_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user}"
env_file="${XDG_CONFIG_HOME:-$HOME/.config}/risk-engine/risk.env"
units=(risk-worker.service risk-ui.service risk-daily.service risk-daily.timer
       risk-backup.service risk-backup.timer)

while [[ $# -gt 0 ]]; do
  case "$1" in
    --venv) venv="$(cd "$2" && pwd)"; shift 2 ;;
    --enable) enable=1; shift ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done

for cmd in risk-worker risk-ui risk-backup; do
  if [[ ! -x "$venv/bin/$cmd" ]]; then
    echo "error: $venv/bin/$cmd not found. Create the virtualenv first:" >&2
    echo "  python3 -m venv $venv && $venv/bin/pip install -e \"${repo}[yahoo,ui]\"" >&2
    exit 1
  fi
done

mkdir -p "$unit_dir"
for u in "${units[@]}"; do
  sed -e "s|%h/risk/.venv|$venv|g" -e "s|%h/risk/docs|$repo/docs|g" \
      -e "s|%h/.config/risk-engine/risk.env|$env_file|g" "$here/$u" > "$unit_dir/$u"
  echo "installed $unit_dir/$u"
done

if [[ ! -e "$env_file" ]]; then
  mkdir -p "$(dirname "$env_file")"
  ( umask 077; sed "s|/home/YOU|$HOME|" "$here/risk.env.example" > "$env_file" )
  echo "created $env_file: check RISK_DATA_DIR and RISK_SOURCE, and set RISK_BACKUP_DIR"
else
  echo "kept existing $env_file"
fi

if [[ -n "${SYSTEMD_USER_DIR:-}" ]]; then
  echo "SYSTEMD_USER_DIR set: not touching systemd"
  exit 0
fi

systemctl --user daemon-reload
if [[ $enable -eq 1 ]]; then
  systemctl --user enable --now risk-worker.service risk-ui.service risk-daily.timer risk-backup.timer
  loginctl enable-linger "$USER" || echo "warning: enable-linger failed; units start only while you are logged in" >&2
  systemctl --user list-timers 'risk-*' --no-pager
else
  cat <<MSG

Next, after checking $env_file:
  systemctl --user enable --now risk-worker.service risk-ui.service risk-daily.timer risk-backup.timer
  loginctl enable-linger "$USER"     # start them at boot, without logging in
MSG
fi
