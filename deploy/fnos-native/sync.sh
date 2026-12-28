#!/bin/bash
set -eu
state="${TRIM_PKGVAR}/state-v1"
fail() {
    printf '%s\n' '目录授权未同步，请检查应用数据目录权限和 Python 运行时，然后重新保存授权。' > "${TRIM_TEMP_LOGFILE:-/dev/stderr}" || true
    # The interpreter itself may be missing. Invalidate stale grants even then.
    if ! touch "$state/mounts-sync-error.txt" && ! rm -f "$state/authorized-mounts.json"; then
        # An unwritable state volume cannot record the revocation. Stop the
        # running service instead of continuing with the last good manifest.
        "${TRIM_APPDEST}/service.sh" stop
    fi
    exit 1
}
umask 077
mkdir -p "$state" || fail
python="${PHOTOJETTY_SETUP_PYTHON:-}"
if [[ -z "$python" ]]; then
    python=$(bash "${TRIM_APPDEST}/runtime_path.sh") || fail
fi
"$python" -B "${TRIM_APPDEST}/gateway_key.py" --sync-accessible-native || fail
