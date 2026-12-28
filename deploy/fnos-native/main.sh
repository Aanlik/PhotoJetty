#!/bin/bash
set -eu
log="${TRIM_PKGVAR}/info.log"
pidfile="${TRIM_PKGVAR}/app.pid"
boot="${TRIM_APPDEST}/native_boot.py"


fail() {
    printf '%s\n' "$1" >> "$log" || true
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

case "${1:-}" in
    start|stop|status) ;;
    *) exit 1 ;;
esac
if ! python=$(bash "${TRIM_APPDEST}/runtime_path.sh"); then
    if [[ "$1" == status ]]; then exit 3; fi
    fail '缺少应用 Python 环境，请重新安装或更新应用。'
fi

pid=
if [[ -r "$pidfile" ]]; then pid=$(cat "$pidfile"); fi
case "${1:-}" in
    status) if ours "$pid"; then exit 0; else exit 3; fi ;;
    start)
        if ours "$pid"; then
            if ready "$pid"; then exit 0; fi
            fail '进程存在但网关尚未就绪，请检查 info.log 后重新启动。'
        fi
        [[ -x "$python" ]] || fail '缺少应用虚拟环境，请修复 Python 3.12 依赖并重新配置应用。'
        "$python" -B "$boot" >> "$log" 2>&1 &
        pid=$!
        printf '%s\n' "$pid" > "$pidfile" || { stop_pid "$pid"; fail '无法保存进程号，请检查应用数据目录权限。'; }
        for _ in {1..20}; do
            ours "$pid" || break
            if ready "$pid"; then exit 0; fi
            sleep 0.5
        done
        stop_pid "$pid"
        rm -f "$pidfile"
        fail '服务未能通过网关就绪检查，请查看应用 info.log 并检查运行时及目录权限。'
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
