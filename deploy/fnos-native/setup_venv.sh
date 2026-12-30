#!/bin/bash
set -euo pipefail
PY_BIN="/var/apps/python312/target/bin/python3"
app="${TRIM_APPDEST}"
state="${TRIM_PKGVAR}"
slots="$state/python-envs"
selection="$app/.pj-python-env"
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
"$PY_BIN" -B "$app/gateway_key.py" --fnos-install ||
    fail '邮件密钥初始化未完成，请检查应用数据目录和密钥目录的权限后重试。'
mkdir -p "$slots"
matches() {
    [[ -f "$venv/.pj-runtime" ]] &&
    [[ "$(cat "$venv/.pj-runtime")" == "$runtime" ]] &&
    cmp -s "$app/requirements.txt" "$venv/.pj-app-requirements" &&
    cmp -s "$app/engine-requirements.txt" "$venv/.pj-engine-requirements" &&
    healthy
}

created=
receipt=
cleanup() {
    local rc=$?
    if [[ -n "$receipt" ]]; then rm -f -- "$receipt"; fi
    if [[ $rc != 0 && -n "$created" ]]; then rm -rf -- "$created"; fi
}
trap cleanup EXIT
selected=
for venv in "$slots"/env.*; do
    [[ -d "$venv" && ! -L "$venv" ]] || continue
    if matches; then
        selected="$venv"
        stage 'reuse verified Python environment'
        break
    fi
done
if [[ -z "$selected" ]]; then
    created=$(mktemp -d "$slots/env.XXXXXXXX")
    venv="$created"
    stage 'create Python environment'
    "$PY_BIN" -m venv "$venv" ||
        fail '无法创建应用 Python 环境，请检查应用数据目录的权限和可用空间，并确认官方 Python 3.12 运行时正常。'
    stage 'install dependencies'
    opts=(--disable-pip-version-check --no-cache-dir --timeout 15 --retries 2
          -r "$app/requirements.txt" -r "$app/engine-requirements.txt")
    if ! "$venv/bin/pip" install "${opts[@]}"; then
        stage 'retry dependencies using mirror'
        "$venv/bin/pip" install -i https://pypi.tuna.tsinghua.edu.cn/simple "${opts[@]}" ||
            fail '默认源和备用镜像均未能安装 Python 依赖。请检查 NAS 网络、DNS 和应用数据卷可用空间后重试。'
    fi
    healthy || fail '应用 Python 依赖校验失败，请确认官方 Python 3.12 运行时正常后重试安装或升级。'
    printf '%s\n' "$runtime" > "$venv/.pj-runtime"
    cp "$app/requirements.txt" "$venv/.pj-app-requirements"
    cp "$app/engine-requirements.txt" "$venv/.pj-engine-requirements"
    selected="$venv"
fi

# Bind selection to this app payload, not to the shared app data directory.
# fnOS can restore the previous payload without changing its Python environment.
[[ ! -e "$selection" || -f "$selection" ]] && [[ ! -L "$selection" ]] ||
    fail '应用 Python 环境记录不是普通文件，拒绝覆盖。'
receipt=$(mktemp "$app/.pj-python-env.XXXXXXXX")
printf '%s\n' "${selected##*/}" > "$receipt"
PHOTOJETTY_SETUP_PYTHON="$selected/bin/python" "$app/sync.sh"
mv -f -- "$receipt" "$selection"
created=
stage 'permissions synchronized'
