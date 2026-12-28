#!/bin/bash
set -eu
log="${TRIM_PKGVAR}/info.log"
pidfile="${TRIM_PKGVAR}/app.pid"
python="${TRIM_PKGVAR}/venv/bin/python"
boot="${TRIM_APPDEST}/native_boot.py"
venv="${TRIM_PKGVAR}/venv"
previous="${TRIM_PKGVAR}/.previous-venv"


fail() {
    printf '%s\n' "$1" > "${TRIM_TEMP_LOGFILE:-/dev/stderr}"
    exit 1
}

# A PID from a previous boot may now belong to a different service.
ours() {
    [[ "${1:-}" =~ ^[1-9][0-9]*$ ]] || return 1
    local args
    args=$(ps -ww -p "$1" -o args= 2>/dev/null) || return 1
    [[ "$args" == "$python -B $boot" || "$args" == "$python -B -m app.main --standalone --gateway-origin auto --allow-manual-backup --enable-scheduler --enable-smtp" ]]
}

ready() {
    "$python" -B "${TRIM_APPDEST}/probe.py" "${TRIM_APPDEST}/app.sock" "$1"
}

stop_pid() {
    local child=$1
    ours "$child" || return 0
    kill -TERM "$child" 2>/dev/null || true
    for _ in {1..20}; do
        ours "$child" || return 0
        sleep 0.5
    done
    if ours "$child"; then kill -KILL "$child" 2>/dev/null || true; fi
}

commit_environment() {
    if [[ -d "$previous" && ! -L "$previous" ]]; then
        rm -rf -- "$previous"
    fi
}

restore_environment() {
    [[ -d "$previous" && ! -L "$previous" ]] || return 1
    local failed
    failed=$(mktemp -d "${TRIM_PKGVAR}/.failed-venv.XXXXXX") || return 1
    if [[ -e "$venv" ]]; then mv -- "$venv" "$failed/venv" || return 1; fi
    if ! mv -- "$previous" "$venv"; then
        if [[ -e "$failed/venv" ]]; then mv -- "$failed/venv" "$venv"; fi
        return 1
    fi
    rm -rf -- "$failed"
}

fail_start() {
    if restore_environment; then
        fail "$1 已恢复升级前的 Python 环境；如需回退软件，请同时恢复对应旧包。"
    fi
    fail "$1"
}

pid=
if [[ -r "$pidfile" ]]; then pid=$(cat "$pidfile"); fi
case "${1:-}" in
    status) if ours "$pid"; then exit 0; else exit 3; fi ;;
    start)
        if ours "$pid"; then
            if ready "$pid"; then commit_environment; exit 0; fi
            fail '进程存在但网关尚未就绪，请检查 info.log 后重新启动。'
        fi
        [[ -x "$python" ]] || fail_start '缺少应用虚拟环境，请修复 Python 3.12 依赖并重新配置应用。'
        "$python" -B "$boot" >> "$log" 2>&1 &
        pid=$!
        printf '%s\n' "$pid" > "$pidfile" || { stop_pid "$pid"; fail_start '无法保存进程号，请检查应用数据目录权限。'; }
        for _ in {1..20}; do
            ours "$pid" || break
            if ready "$pid"; then commit_environment; exit 0; fi
            sleep 0.5
        done
        stop_pid "$pid"
        rm -f "$pidfile"
        fail_start '服务未能通过网关就绪检查，请查看应用 info.log 并检查运行时及目录权限。'
        ;;
    stop)
        stop_pid "$pid"
        # Engines run in separate sessions. Reap orphans after a forced service stop.
        if command -v pkill >/dev/null 2>&1; then
            # Restrict orphan cleanup to engines using this installation's private sessions.
            local_pattern=$(printf '%s' "${TRIM_PKGVAR}/state-v1/" | sed 's/[][\.^$*+?(){}|]/\\&/g')
            pkill -u "$(id -u)" -TERM -f " -m (starters\.icloudpd|icloudpd\.photojetty_session) .*--cookie-directory ${local_pattern}" 2>/dev/null || true
            sleep 1
            pkill -u "$(id -u)" -KILL -f " -m (starters\.icloudpd|icloudpd\.photojetty_session) .*--cookie-directory ${local_pattern}" 2>/dev/null || true
        fi
        rm -f "$pidfile"
        ;;
    *) exit 1 ;;
esac
