#!/usr/bin/env bash
set -eu
if ! command -v python3 >/dev/null; then
    if [[ $(uname -s) == Linux ]] && (( EUID == 0 )) && command -v apt-get >/dev/null; then
        apt-get update
        apt-get install -y python3
    else
        echo "Install Python 3.8 or newer and run sudo ./install.sh on Linux." >&2
        exit 1
    fi
fi
exec python3 -I "$(dirname -- "$(realpath -- "$0")")/install.py" "$@"
