#!/bin/bash
set -eu

# A selection is exactly one ASCII slot name followed by a newline.
read_slot() {
    local marker="$1/.pj-python-env" slot size
    [[ -f "$marker" && ! -L "$marker" ]] || return 1
    size=$(wc -c < "$marker") || return 1
    [[ "$size" -eq 13 ]] || return 1
    IFS= read -r slot < "$marker" || return 1
    LC_ALL=C
    [[ "$slot" =~ ^env\.[A-Za-z0-9]{8}$ ]] || return 1
    printf '%s\n' "$slot"
}

if [[ "${1:-}" == --slot ]]; then
    read_slot "$2"
else
    slot=$(read_slot "${TRIM_APPDEST}")
    printf '%s\n' "${TRIM_PKGVAR}/python-envs/$slot/bin/python"
fi
