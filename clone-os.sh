#!/bin/bash
set -eu
exec /usr/bin/python3 -I "$(dirname -- "$(realpath -- "$0")")/linux_clone.py" "$@"
