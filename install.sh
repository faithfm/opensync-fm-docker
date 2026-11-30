#!/usr/bin/env bash
# Install the helper and start OpenSync FM on a Linux host.
set -euo pipefail

fail() {
    echo "Install failed: $*" >&2
    exit 1
}

[[ $(uname -s) == Linux ]] || fail "a Linux host is required."
(( EUID == 0 )) || fail "run sudo ./install.sh from the cloned repository."
helper=$(dirname -- "$(realpath -- "$0")")/osfm
[[ -f $helper ]] || fail "the osfm helper must be beside install.sh."

# These IDs are part of the image's storage ownership contract.
name=opensyncfm
uid=2001
gid=901
if getent group "$name" >/dev/null; then
    [[ $(getent group "$name" | cut -d: -f3) == "$gid" ]] || fail "$name group must have GID $gid."
elif getent group "$gid" >/dev/null; then
    fail "GID $gid is already assigned to another group."
fi
if id "$name" >/dev/null 2>&1; then
    [[ $(id -u "$name") == "$uid" && $(id -g "$name") == "$gid" ]] || fail "$name must have UID $uid and primary GID $gid."
elif getent passwd "$uid" >/dev/null; then
    fail "UID $uid is already assigned to another user."
fi

if ! command -v docker >/dev/null; then
    command -v apt-get >/dev/null || fail "install Docker Engine first on this distribution."
    apt-get update
    apt-get install -y docker.io
    systemctl enable --now docker
fi
docker info >/dev/null || fail "start the local Docker daemon and rerun."

getent group "$name" >/dev/null || groupadd -g "$gid" "$name"
id "$name" >/dev/null 2>&1 || useradd -u "$uid" -g "$gid" -M -s /usr/sbin/nologin "$name"
if getent group audio >/dev/null; then
    usermod -aG audio "$name"
fi
if [[ -n ${SUDO_USER:-} && $SUDO_USER != root ]]; then
    usermod -aG "$name" "$SUDO_USER"
fi

install -d -m 2775 -o "$uid" -g "$gid" /opensyncfm /opensyncfm/logs /opensyncfm/debug
install -D -m 0755 "$helper" /usr/local/bin/osfm

# Leave existing containers, including stopped ones, under the operator's control.
existing=$(docker container ls -a --filter 'name=^/opensyncfm$' --format '{{.Status}}')
if [[ -n $existing ]]; then
    echo "Existing opensyncfm container: $existing. Skipping pull and start."
else
    /usr/local/bin/osfm pull
    /usr/local/bin/osfm start
    echo "Open the dashboard at http://$(hostname):4000 to configure Studio or Broadcast."
fi
