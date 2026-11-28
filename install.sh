#!/usr/bin/env bash
# Klipper Fleet Manager - easy installer, runs on the Proxmox host.
#
# Straight from GitHub:
#   bash <(curl -fsSL https://raw.githubusercontent.com/StofflHD/klipper-fleet-manager/main/install.sh)
# or from a local copy of the project: bash install.sh
#
#   bash install.sh              install: creates the LXC and sets everything up
#   bash install.sh --update     update the app, keeps printers, login and settings
#   bash install.sh --uninstall  delete the container (asks first)
#   -y / --yes                   no questions, use defaults / preset variables
#
# Every question can be preset, e.g. unattended:
#   KFM_CTID=160 KFM_NET=192.168.1.60/24 KFM_GW=192.168.1.1 bash install.sh -y
# GitHub:    KFM_REPO (default StofflHD/klipper-fleet-manager) KFM_REF (branch/tag, default main)
# Variables: KFM_CTID KFM_HOSTNAME KFM_ROOTFS_STORAGE KFM_TEMPLATE_STORAGE KFM_BRIDGE
#            KFM_NET (dhcp | 192.168.1.60/24) KFM_GW
#            KFM_USER KFM_PASSWORD (web UI login; with -y and no password a random one is generated)
#            KFM_ROOT_PASSWORD (container root password; with -y and unset the container has none)
set -euo pipefail

APP_DIR=/opt/klipper-fleet-manager
MARK=klipper-fleet-manager
SERVICE=klipper-fleet-manager
PORT=8080
LOG=/var/log/klipper-fleet-manager-install.log

REPO="${KFM_REPO:-StofflHD/klipper-fleet-manager}"
REF="${KFM_REF:-main}"
ONELINER="bash <(curl -fsSL https://raw.githubusercontent.com/$REPO/$REF/install.sh)"

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORIG_ARGS=("$@")

RD=$'\e[31m' GN=$'\e[32m' YW=$'\e[33m' BL=$'\e[36m' BD=$'\e[1m' CL=$'\e[0m'
info() { echo -e "${BL}➜${CL} $*"; }
ok()   { echo -e "${GN}✔${CL} $*"; }
warn() { echo -e "${YW}⚠${CL} $*"; }
die()  { echo -e "${RD}✘ $*${CL}" >&2; exit 1; }

YES=0
ACTION=install
for a in "$@"; do
  case "$a" in
    -y | --yes) YES=1 ;;
    --update) ACTION=update ;;
    --uninstall) ACTION=uninstall ;;
    -h | --help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a (see --help)" ;;
  esac
done

# ask VAR "question" default - keeps a preset $VAR, otherwise asks (Enter = default)
ask() {
  local var=$1 question=$2 def=$3 answer
  [[ -n "${!var:-}" ]] && return 0
  if [[ $YES == 1 ]]; then
    printf -v "$var" '%s' "$def"
    return 0
  fi
  read -r -p "${YW}?${CL} $question [${BD}${def}${CL}]: " answer </dev/tty
  printf -v "$var" '%s' "${answer:-$def}"
}

confirm() {
  [[ $YES == 1 ]] && return 0
  local a
  read -r -p "${YW}?${CL} $1 [y/N]: " a </dev/tty
  [[ "$a" =~ ^[jJyY]$ ]]
}

# run a step, output goes to $LOG; on error show its tail
step() {
  local msg=$1
  shift
  info "$msg …"
  if ! "$@" >>"$LOG" 2>&1; then
    echo
    tail -n 25 "$LOG" >&2
    die "$msg failed (full log: $LOG)"
  fi
  ok "$msg"
}

# C.UTF-8: the Debian template doesn't have the host's locale
ct_exec() { pct exec "$CTID" -- env LANG=C.UTF-8 LC_ALL=C.UTF-8 bash -c "$1"; }

# read a secret twice (min. 8 chars); empty input -> $2 decides (random | none)
GENERATED_PW=0
ask_password() {
  [[ -n ${KFM_PASSWORD:-} ]] && return 0
  if [[ $YES == 1 ]]; then
    KFM_PASSWORD=$(openssl rand -hex 8)
    GENERATED_PW=1
    return 0
  fi
  local p1 p2
  while true; do
    read -r -s -p "${YW}?${CL} Password for the web UI (empty = generate a random one): " p1 </dev/tty
    echo
    if [[ -z $p1 ]]; then
      KFM_PASSWORD=$(openssl rand -hex 8)
      GENERATED_PW=1
      return 0
    fi
    ((${#p1} >= 8)) || { warn "At least 8 characters"; continue; }
    read -r -s -p "${YW}?${CL} Repeat password: " p2 </dev/tty
    echo
    [[ $p1 == "$p2" ]] && { KFM_PASSWORD=$p1; return 0; }
    warn "Passwords do not match"
  done
}

ROOT_PW_SET=0
ask_root_password() {
  if [[ -n ${KFM_ROOT_PASSWORD:-} ]]; then
    ((${#KFM_ROOT_PASSWORD} >= 8)) || die "KFM_ROOT_PASSWORD needs at least 8 characters"
    ROOT_PW_SET=1
    return 0
  fi
  [[ $YES == 1 ]] && return 0
  local p1 p2
  while true; do
    read -r -s -p "${YW}?${CL} Root password for the container (empty = none, access via 'pct enter'): " p1 </dev/tty
    echo
    [[ -z $p1 ]] && return 0
    ((${#p1} >= 8)) || { warn "At least 8 characters"; continue; }
    read -r -s -p "${YW}?${CL} Repeat root password: " p2 </dev/tty
    echo
    [[ $p1 == "$p2" ]] && { KFM_ROOT_PASSWORD=$p1; ROOT_PW_SET=1; return 0; }
    warn "Passwords do not match"
  done
}

# secrets go in via stdin, never as an argument (would show up in ps / the log)
set_root_password() { printf 'root:%s\n' "$KFM_ROOT_PASSWORD" | pct exec "$CTID" -- chpasswd; }
set_login() {
  printf '%s\n' "$KFM_PASSWORD" |
    pct exec "$CTID" -- env LANG=C.UTF-8 LC_ALL=C.UTF-8 \
      bash -c "cd $APP_DIR && venv/bin/python -m app.passwd --stdin '$KFM_USER'"
}

print_login() {
  if [[ $GENERATED_PW == 1 ]]; then
    echo -e "  Login:         ${BD}$KFM_USER${CL} / ${BD}$KFM_PASSWORD${CL}  ${YW}(write it down now, it is not stored)${CL}"
  else
    echo -e "  Login:         ${BD}$KFM_USER${CL} with your password"
  fi
  echo "  New password:  in the web UI (menu) or"
  echo "                 pct exec $CTID -- bash -c 'cd $APP_DIR && venv/bin/python -m app.passwd'"
}

storages() { pvesm status --content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1, $2}'; }

pick_storage() {
  local list
  list=$(storages "$1")
  { echo "$list" | awk -v n="${2:-}" '$1==n {print $1}'
    echo "$list" | awk -v t="${3:-}" '$2==t {print $1}'
    echo "$list" | awk '{print $1}'
  } | grep -m1 . || true
}

require_storage() { pvesm status --storage "$1" >/dev/null 2>&1 || die "Storage '$1' does not exist"; }

# containers created by this installer carry the tag $MARK
installed_ctids() {
  grep -l "^tags:.*\b$MARK\b" /etc/pve/lxc/*.conf 2>/dev/null | sed 's#.*/##; s#\.conf$##' | sort -n || true
}

pick_template() {
  pveam update >>"$LOG" 2>&1 || warn "pveam update failed, using the existing template list"
  local v t
  for v in 13 12; do
    t=$(pveam available --section system | awk '{print $2}' | grep -E "^debian-$v-standard_.*_amd64" | sort -V | tail -n1)
    [[ -n $t ]] && { echo "$t"; return 0; }
  done
  die "No Debian template found (pveam available --section system)"
}

create_ct() {
  local net="name=eth0,bridge=$KFM_BRIDGE,ip=$KFM_NET"
  [[ $KFM_NET != dhcp && -n ${KFM_GW:-} ]] && net+=",gw=$KFM_GW"
  pct create "$CTID" "$KFM_TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
    --hostname "$KFM_HOSTNAME" --cores 1 --memory 512 --swap 512 \
    --rootfs "$KFM_ROOTFS_STORAGE:4" --net0 "$net" \
    --unprivileged 1 --features nesting=1 --onboot 1 \
    --tags "$MARK" --description "Klipper Fleet Manager (web UI port $PORT)"
  pct start "$CTID"
}

wait_for_network() {
  local i
  for i in $(seq 1 60); do
    ct_exec "getent hosts deb.debian.org" >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "Container $CTID has no network/DNS after 2 minutes" >&2
  return 1
}

# copy the project into the CT and run the in-container installer
push_app() {
  local tgz
  tgz=$(mktemp --suffix=.tar.gz)
  tar -czf "$tgz" -C "$SRC" --exclude=./.venv --exclude=./data --exclude=./.env \
    --exclude=__pycache__ --exclude=./.git .
  pct push "$CTID" "$tgz" /tmp/kfm-src.tar.gz
  rm -f "$tgz"
  ct_exec "rm -rf /tmp/kfm-src && mkdir -p /tmp/kfm-src && tar -xzf /tmp/kfm-src.tar.gz -C /tmp/kfm-src \
    && bash /tmp/kfm-src/deploy/install.sh --quiet; rc=\$?; rm -rf /tmp/kfm-src /tmp/kfm-src.tar.gz; exit \$rc"
}

wait_for_web() {
  local i
  for i in $(seq 1 30); do
    ct_exec "curl -fs --max-time 2 http://127.0.0.1:$PORT/api/auth/state" >/dev/null 2>&1 && return 0
    sleep 2
  done
  ct_exec "journalctl -u $SERVICE -n 30 --no-pager" >&2 || true
  return 1
}

ct_ip() { pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}'; }

banner() {
  echo -e "\n${BD}Klipper Fleet Manager${CL} – $1\n"
  echo "Log: $LOG" >"$LOG"
}

moonraker_hint() {
  local ip
  ip=$(ct_ip)
  echo
  echo -e "  ${BD}On every printer${CL}, allow this container in moonraker.conf (Fluidd: Configuration → moonraker.conf):"
  echo "      [authorization]"
  echo "      trusted_clients:"
  echo "          ${ip:-<container-ip>}/32"
  echo "  then restart Moonraker. Alternatively enter an API key per printer in the web UI."
}

# --- actions ----------------------------------------------------------------

do_install() {
  banner "Install"

  ask KFM_CTID "Container ID" "$(pvesh get /cluster/nextid)"
  CTID=$KFM_CTID
  [[ $CTID =~ ^[0-9]+$ ]] || die "Invalid container ID"
  pct status "$CTID" >/dev/null 2>&1 && die "CT $CTID already exists. To update: $ONELINER --update"

  ask KFM_HOSTNAME "Hostname" "klipper-fleet"
  ask KFM_ROOTFS_STORAGE "Storage for the container" "$(pick_storage rootdir local-lvm lvmthin)"
  require_storage "$KFM_ROOTFS_STORAGE"
  ask KFM_TEMPLATE_STORAGE "Storage for the Debian template" "$(pick_storage vztmpl local)"
  require_storage "$KFM_TEMPLATE_STORAGE"
  ask KFM_BRIDGE "Network bridge" "vmbr0"
  ip link show "$KFM_BRIDGE" >/dev/null 2>&1 || die "Bridge '$KFM_BRIDGE' does not exist"
  echo -e "  ${BL}Tip:${CL} a fixed IP makes the Moonraker setting (trusted_clients) permanent."
  ask KFM_NET "IP address (dhcp or e.g. 192.168.1.60/24)" "dhcp"
  [[ $KFM_NET == dhcp ]] || ask KFM_GW "Gateway" "$(ip -4 route show default | awk '{print $3; exit}')"

  echo
  ask KFM_USER "Username for the web UI" "admin"
  [[ $KFM_USER =~ ^[A-Za-z0-9._-]{1,40}$ ]] || die "Username: only letters, digits, . _ -"
  ask_password
  ask_root_password

  echo -e "\n${BD}Summary${CL}
  Container   $CTID ($KFM_HOSTNAME), 1 CPU, 512 MB RAM, 4 GB on $KFM_ROOTFS_STORAGE
  Network     $KFM_BRIDGE, $KFM_NET${KFM_GW:+, gateway $KFM_GW}
  Login       $KFM_USER
  Root login  $([[ $ROOT_PW_SET == 1 ]] && echo "password set" || echo "no password (pct enter $CTID)")\n"
  confirm "Start the installation?" || die "Aborted"
  echo

  TEMPLATE=$(pick_template)
  if ! pveam list "$KFM_TEMPLATE_STORAGE" | grep -q "$TEMPLATE"; then
    step "Download template $TEMPLATE" pveam download "$KFM_TEMPLATE_STORAGE" "$TEMPLATE"
  fi
  step "Create and start container $CTID" create_ct
  [[ $ROOT_PW_SET == 1 ]] && step "Set root password" set_root_password
  step "Wait for network" wait_for_network
  step "Install app (takes 1–3 minutes)" push_app
  step "Set up login" set_login
  step "Start service" ct_exec "systemctl restart $SERVICE"
  step "Check web UI" wait_for_web

  echo -e "\n${GN}${BD}Done!${CL} Web UI: ${BD}http://$(ct_ip):$PORT${CL}"
  print_login
  if [[ $ROOT_PW_SET == 1 ]]; then
    echo "  Root shell:    console or pct enter $CTID (root with your password)"
  else
    echo "  Root shell:    pct enter $CTID (no root password set; later: pct exec $CTID -- passwd)"
  fi
  echo "  Settings:      pct exec $CTID -- nano $APP_DIR/.env  (then: pct exec $CTID -- systemctl restart $SERVICE)"
  echo "  Update:        update  (inside the container), or on this host: $ONELINER --update"
  moonraker_hint
  echo -e "\n  ${YW}The connection is unencrypted (HTTP) – use it only on your home network or behind an HTTPS reverse proxy.${CL}"
}

do_update() {
  banner "Update"
  local found
  found=$(installed_ctids | head -n1)
  ask KFM_CTID "Container ID of the installation" "${found:-}"
  CTID=$KFM_CTID
  pct config "$CTID" >/dev/null 2>&1 || die "CT $CTID does not exist"
  pct status "$CTID" | grep -q running || step "Start container $CTID" pct start "$CTID"
  step "Wait for network" wait_for_network
  step "Update app (printers, login and settings are kept)" push_app
  step "Restart service" ct_exec "systemctl restart $SERVICE"
  step "Check web UI" wait_for_web
  echo -e "\n${GN}${BD}Update done.${CL} http://$(ct_ip):$PORT"
}

do_uninstall() {
  banner "Uninstall"
  local found a
  found=$(installed_ctids | head -n1)
  ask KFM_CTID "Container ID of the installation" "${found:-}"
  CTID=$KFM_CTID
  [[ $CTID =~ ^[0-9]+$ ]] || die "Invalid container ID"
  pct config "$CTID" >/dev/null 2>&1 || die "CT $CTID does not exist"
  pct config "$CTID" | grep -q "^tags:.*$MARK" || warn "CT $CTID has no '$MARK' tag – is this really the fleet manager?"
  # never preselected, also not with -y
  read -r -p "${YW}?${CL} Permanently delete container $CTID including its data? [y/N]: " a </dev/tty || a=n
  if [[ $a =~ ^[jJyY]$ ]]; then
    pct status "$CTID" | grep -q running && step "Stop container" pct stop "$CTID"
    step "Delete container $CTID" pct destroy "$CTID" --purge
    info "Remember to remove the container's IP from trusted_clients in moonraker.conf on your printers."
  else
    info "Container $CTID is kept"
  fi
}

# Run via curl: the project files aren't next to this script, download and re-run
fetch_source() {
  local dir
  info "Downloading $REPO ($REF) from GitHub …"
  dir=$(mktemp -d /tmp/kfm-src.XXXXXX)
  if ! curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$dir" --strip-components=1; then
    rm -rf "$dir"
    die "Download failed – check the internet connection, KFM_REPO and KFM_REF"
  fi
  [[ -f $dir/install.sh && -f $dir/app/main.py ]] || die "Downloaded archive is incomplete"
  ok "Source downloaded"
  KFM_FETCHED_SRC="$dir" exec bash "$dir/install.sh" "${ORIG_ARGS[@]}"
}

# --- main -------------------------------------------------------------------

[[ $EUID -eq 0 ]] || die "Please run as root"
command -v pveversion >/dev/null 2>&1 || die "This script runs on the Proxmox host, not inside a container"
if [[ $ACTION != uninstall ]]; then
  if [[ ! -f $SRC/app/main.py || ! -f $SRC/deploy/install.sh ]]; then
    [[ -z ${KFM_FETCHED_SRC:-} ]] || die "Project files are missing in the downloaded archive"
    fetch_source
  fi
fi
if [[ -n ${KFM_FETCHED_SRC:-} && $SRC == "$KFM_FETCHED_SRC" ]]; then
  trap 'rm -rf "$KFM_FETCHED_SRC"' EXIT
fi

# Copied over from Windows? CRLF line endings would break the scripts in the container.
if [[ $ACTION != uninstall ]]; then
  find "$SRC/app" "$SRC/deploy" "$SRC/requirements.txt" "$SRC/.env.example" -type f \
    \( -name '*.sh' -o -name '*.py' -o -name '*.service' -o -name '*.txt' -o -name '*.js' \
    -o -name '*.css' -o -name '*.html' -o -name '*.json' -o -name '.env.example' \) -exec sed -i 's/\r$//' {} +
fi

case $ACTION in
  install) do_install ;;
  update) do_update ;;
  uninstall) do_uninstall ;;
esac
