#!/usr/bin/env bash
# KFM_SELF_UPDATE - installed as /usr/bin/update in the KFM container.
#
#   update            update KFM to the latest version from GitHub
#   update --check    only show whether an update is available
#   update --force    reinstall even if the version is the same
#
# Printers, login and settings are kept.
set -euo pipefail

REPO="${KFM_REPO:-StofflHD/klipper-fleet-manager}"
REF="${KFM_REF:-main}"
DEST=/opt/klipper-fleet-manager
PORT=8080

RD=$'\e[31m' GN=$'\e[32m' BL=$'\e[36m' BD=$'\e[1m' CL=$'\e[0m'
info() { echo -e "${BL}➜${CL} $*"; }
ok()   { echo -e "${GN}✔${CL} $*"; }
die()  { echo -e "${RD}✘ $*${CL}" >&2; exit 1; }

CHECK=0
FORCE=0
for a in "$@"; do
  case "$a" in
    --check) CHECK=1 ;;
    --force) FORCE=1 ;;
    -h | --help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a (see --help)" ;;
  esac
done

[[ $EUID -eq 0 ]] || die "Please run as root"
[[ -d $DEST/app ]] || die "KFM is not installed in $DEST"

installed=$(tr -d '[:space:]' <"$DEST/VERSION" 2>/dev/null || true)
installed=${installed:-unknown}
latest=$(curl -fsSL --max-time 20 "https://raw.githubusercontent.com/$REPO/$REF/VERSION" | tr -d '[:space:]') ||
  die "Cannot reach GitHub ($REPO)"
[[ $latest =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Unexpected version from GitHub: '$latest'"
info "Installed: ${BD}$installed${CL}, latest: ${BD}$latest${CL}"

if [[ $installed == "$latest" && $FORCE == 0 ]]; then
  ok "KFM is up to date"
  exit 0
fi
if [[ $CHECK == 1 ]]; then
  info "Update available: $installed → $latest (run: update)"
  exit 0
fi

tmp=$(mktemp -d /tmp/kfm-update.XXXXXX)
trap 'rm -rf "$tmp"' EXIT

info "Downloading $REPO ($REF) …"
curl -fsSL --max-time 120 "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$tmp" --strip-components=1 ||
  die "Download failed"
[[ -f $tmp/deploy/install.sh && -f $tmp/app/main.py ]] || die "Downloaded archive is incomplete"

if [[ -f $DEST/data/kfm.db ]]; then
  cp -p "$DEST/data/kfm.db" "$DEST/data/kfm.db.before-update"
  ok "Database backed up to data/kfm.db.before-update"
fi

info "Installing (takes up to a minute) …"
log=$(mktemp)
if ! bash "$tmp/deploy/install.sh" --quiet >"$log" 2>&1; then
  tail -n 25 "$log" >&2
  die "Installation failed (log: $log)"
fi
rm -f "$log"

systemctl restart klipper-fleet-manager
for _ in $(seq 1 30); do
  if curl -fs --max-time 2 "http://127.0.0.1:$PORT/api/auth/state" >/dev/null; then
    ok "KFM updated to ${BD}$(tr -d '[:space:]' <"$DEST/VERSION")${CL} and running"
    exit 0
  fi
  sleep 2
done
journalctl -u klipper-fleet-manager -n 30 --no-pager >&2 || true
die "KFM does not answer after the update (see the log above)"
