#!/bin/bash
set -euo pipefail
PY_BIN="/var/apps/python312/target/bin/python3"
app="${TRIM_APPDEST}"
state="${TRIM_PKGVAR}"
venv="$state/venv"
previous="$state/.previous-venv"
fail() {
    printf '%s\n' "$1" > "${TRIM_TEMP_LOGFILE:-/dev/stderr}"
    exit 1
}
stage() { printf 'PhotoJetty setup: %s (%ss)\n' "$1" "$SECONDS"; }
runtime_id() {
    "$1" -I -c 'import os,sys
if sys.version_info[:2] != (3, 12): sys.exit(1)
p=os.path.realpath(sys._base_executable); s=os.stat(p)
print(sys.version, p, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)'
}
healthy() {
    [[ -x "$venv/bin/python" ]] &&
    [[ "$(runtime_id "$venv/bin/python")" == "$runtime" ]] &&
    "$venv/bin/python" -I -m pip check &&
    "$venv/bin/python" -I -c 'import fastapi, uvicorn, tomlkit, argon2, cryptography, requests, srp'
}
runtime=$(runtime_id "$PY_BIN") || fail '请在应用中心安装或修复官方 Python 3.12 运行时。'
chmod 700 "$app"
"$PY_BIN" -B "$app/gateway_key.py" --fnos-install
[[ ! -e "$previous" && ! -L "$previous" ]] || fail '上次升级仍等待启动验证；请先启动应用或按部署指南恢复。'

if [[ -f "$venv/.pj-runtime" ]] &&
   [[ "$(cat "$venv/.pj-runtime")" == "$runtime" ]] &&
   cmp -s "$app/requirements.txt" "$venv/.pj-app-requirements" &&
   cmp -s "$app/engine-requirements.txt" "$venv/.pj-engine-requirements" &&
   healthy; then
    stage 'reuse verified Python environment'
    "$app/sync.sh"
    stage 'permissions synchronized'
    exit 0
fi

had_previous=0
if [[ -e "$venv" || -L "$venv" ]]; then
    mv -- "$venv" "$previous"
    had_previous=1
fi
rollback_install() {
    local rc=$?
    if [[ $rc != 0 ]]; then
        rm -rf -- "$venv"
        if [[ "$had_previous" == 1 ]]; then mv -- "$previous" "$venv"; fi
    fi
}
trap rollback_install EXIT
stage 'create Python environment'
"$PY_BIN" -m venv "$venv"
stage 'install dependencies'
opts=(--disable-pip-version-check --no-cache-dir --timeout 15 --retries 2
      -r "$app/requirements.txt" -r "$app/engine-requirements.txt")
if ! "$venv/bin/pip" install "${opts[@]}"; then
    stage 'retry dependencies using mirror'
    "$venv/bin/pip" install -i https://pypi.tuna.tsinghua.edu.cn/simple "${opts[@]}"
fi
healthy
printf '%s\n' "$runtime" > "$venv/.pj-runtime"
cp "$app/requirements.txt" "$venv/.pj-app-requirements"
cp "$app/engine-requirements.txt" "$venv/.pj-engine-requirements"
"$app/sync.sh"
stage 'permissions synchronized; awaiting service readiness'
