#!/usr/bin/env bash
# Installs or updates the Klipper Fleet Manager inside a Debian 12/13 LXC.
# Run as root from the project directory: bash deploy/install.sh [--quiet]
# Safe to re-run: keeps .env and data/ (printers, login).
# The easy installer (install.sh on the Proxmox host) calls this with --quiet.
set -euo pipefail

DEST=/opt/klipper-fleet-manager
SRC="$(cd "$(dirname "$0")/.." && pwd)"
QUIET=0
[[ "${1:-}" == "--quiet" ]] && QUIET=1

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl >/dev/null

# the service runs as its own unprivileged user
id kfm >/dev/null 2>&1 || useradd --system --home-dir "$DEST" --shell /usr/sbin/nologin kfm

mkdir -p "$DEST"
# replace code, never data/ or .env
rm -rf "$DEST/app"
cp -r "$SRC/app" "$SRC/requirements.txt" "$SRC/VERSION" "$DEST/"
[ -f "$DEST/.env" ] || cp "$SRC/.env.example" "$DEST/.env"
mkdir -p "$DEST/data"
chown root:kfm "$DEST/.env"
chmod 640 "$DEST/.env"
chown -R kfm:kfm "$DEST/data"
chmod 700 "$DEST/data"

[ -x "$DEST/venv/bin/pip" ] || python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q --upgrade pip
"$DEST/venv/bin/pip" install -q -r "$DEST/requirements.txt"

# "update" command for KFM itself (temp file + mv: update.sh may be running right now)
install -m 0755 "$SRC/deploy/update.sh" /usr/bin/update.kfm-new
mv -f /usr/bin/update.kfm-new /usr/bin/update

cp "$SRC/deploy/klipper-fleet-manager.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q klipper-fleet-manager

[[ $QUIET == 1 ]] && exit 0

cat <<EOF

Installation finished. Next steps:

1. Set the web UI login:
     cd $DEST && sudo -u kfm venv/bin/python -m app.passwd admin

2. Start:
     systemctl restart klipper-fleet-manager

3. Allow this container in moonraker.conf on every printer:
     [authorization]
     trusted_clients:
         $(hostname -I | awk '{print $1}')/32
   (or use an API key per printer, see README)

Web UI: http://$(hostname -I | awk '{print $1}'):8080
EOF
