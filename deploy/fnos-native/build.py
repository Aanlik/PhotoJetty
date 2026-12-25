"""Build the pure native (non-Docker) fnOS FPK declaring install_dep_apps = python312."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tomllib

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / '.build'
FNPACK = BUILD / 'fnpack'


def _render_icons(logo_png: Path, out64: Path, out256: Path) -> None:
    b64 = base64.b64encode(logo_png.read_bytes()).decode('ascii')
    html = (
        '<html><body style="margin:0;padding:0;background:transparent;">'
        f'<img id="i" src="data:image/png;base64,{b64}" '
        'style="display:block;width:256px;height:256px;border-radius:56px;object-fit:cover;" />'
        '</body></html>'
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('TEST_CHROMIUM'))
        page = browser.new_page(viewport={'width': 256, 'height': 256}, device_scale_factor=1)
        page.set_content(html)
        page.screenshot(path=str(out256), omit_background=True)
        page.set_viewport_size({'width': 64, 'height': 64})
        page.evaluate("() => { const i = document.getElementById('i'); i.style.width='64px'; i.style.height='64px'; i.style.borderRadius='14px'; }")
        page.screenshot(path=str(out64), omit_background=True)
        browser.close()


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding='utf-8')
    os.chmod(path, 0o755)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', default='1.1.0', help='Semantic version X.Y.Z')
    parser.add_argument('--app-id', default='photojetty', help='fnOS appname')
    args = parser.parse_args()
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        parser.error('--version must be X.Y.Z')
    if not re.fullmatch(r'[a-z][a-z0-9]{2,31}', args.app_id):
        parser.error('--app-id must be lowercase alphanumeric')
    if not FNPACK.is_file():
        raise SystemExit(f'fnpack not found at {FNPACK}')

    BUILD.mkdir(exist_ok=True)
    ui_out = BUILD / 'native-ui'
    subprocess.run(
        [
            './node_modules/.bin/vite', 'build',
            '--mode', 'gateway',
            '--base', f'/app/{args.app_id}/',
            '--outDir', str(ui_out),
            '--emptyOutDir',
        ],
        cwd=ROOT / 'web',
        check=True,
    )

    deps = tomllib.loads((ROOT / 'engine' / 'pyproject.toml').read_text(encoding='utf-8'))['project']['dependencies']

    with TemporaryDirectory(dir=BUILD) as tmp:
        subprocess.run([str(FNPACK), 'create', args.app_id, '--template', 'native'], cwd=tmp, check=True)
        pkg = Path(tmp) / args.app_id
        app_dir = pkg / 'app'
        for junk in pkg.rglob('.DS_Store'):
            junk.unlink()

        (pkg / 'manifest').write_text(
            f"""appname               = {args.app_id}
version               = {args.version}
display_name          = PhotoJetty
desc                  = iCloud 照片原生备份工具（免 Docker，依赖官方 python312 运行时，直连飞牛授权目录与统一网关）。
platform              = x86
os_min_version        = 1.2.1200
source                = thirdparty
maintainer            = PhotoJetty
distributor           = PhotoJetty
install_dep_apps      = python312
desktop_uidir         = ui
desktop_applaunchname = {args.app_id}.Application
""",
            encoding='utf-8',
        )

        # Copy backend, vendored engine, UI, and requirements (ZERO Python binary bundled!)
        shutil.copytree(ROOT / 'app', app_dir / 'app', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        (app_dir / 'app' / 'deployment.py').write_text(
            'INSTALL_BINDING = None\nARCHIVE_ENGINE = False\nSHARED_ARCHIVE = True\n'
            f'NATIVE_HOST = True\nGATEWAY_PREFIX = {("/app/" + args.app_id)!r}\n',
            encoding='utf-8',
        )
        shutil.copytree(ROOT / 'engine' / 'src', app_dir / 'engine' / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        shutil.copy2(ROOT / 'engine' / 'LICENSE.md', app_dir / 'ENGINE_LICENSE.md')
        shutil.copy2(ROOT / 'LICENSE', app_dir / 'LICENSE')
        shutil.copy2(ROOT / 'requirements.txt', app_dir / 'requirements.txt')
        (app_dir / 'engine-requirements.txt').write_text('\n'.join(deps) + '\n', encoding='utf-8')
        shutil.copy2(ROOT / 'deploy' / 'gateway_key.py', app_dir / 'gateway_key.py')
        shutil.copy2(HERE / 'native_boot.py', app_dir / 'native_boot.py')
        shutil.copytree(ui_out, app_dir / 'public')

        # Render brand icons
        icon64 = pkg / 'ICON.PNG'
        icon256 = pkg / 'ICON_256.PNG'
        _render_icons(ROOT / 'web' / 'public' / 'logo.png', icon64, icon256)
        ui_img = app_dir / 'ui' / 'images'
        ui_img.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon64, ui_img / 'icon_64.png')
        shutil.copy2(icon256, ui_img / 'icon_256.png')

        # Gateway UI config
        (app_dir / 'ui' / 'config').write_text(
            json.dumps(
                {
                    '.url': {
                        f'{args.app_id}.Application': {
                            'title': 'PhotoJetty',
                            'icon': 'images/icon_{0}.png',
                            'type': 'iframe',
                            'gatewayPrefix': f'/app/{args.app_id}',
                            'gatewaySocket': 'app.sock',
                            'url': f'/app/{args.app_id}',
                            'protocol': '',
                            'allUsers': False,
                        }
                    }
                },
                ensure_ascii=False,
                indent=4,
            ) + '\n',
            encoding='utf-8',
        )

        # Resource config: default shared archive directory PhotoJetty-V1
        (pkg / 'config' / 'resource').write_text(
            json.dumps(
                {'data-share': {'shares': [{'name': 'PhotoJetty-V1', 'permission': {'rw': [args.app_id]}}]}},
                ensure_ascii=False,
                indent=2,
            ) + '\n',
            encoding='utf-8',
        )
        (pkg / 'config' / 'privilege').write_text(
            json.dumps({'defaults': {'run-as': 'package'}}, indent=2) + '\n',
            encoding='utf-8',
        )

        setup_venv = r"""#!/bin/bash
set -euo pipefail
PY_BIN="/var/apps/python312/target/bin/python3"
if [ ! -x "${PY_BIN}" ]; then
    PY_BIN="$(command -v python3 || true)"
fi
if [ -z "${PY_BIN}" ]; then
    echo "未找到 Python 3.12 运行时，请先在应用中心安装 Python 3.12" >&2
    exit 1
fi
chmod 700 "${TRIM_APPDEST}"
# Initialize SMTP key BEFORE creating venv so TRIM_PKGVAR is still empty on first install
"${PY_BIN}" -B "${TRIM_APPDEST}/gateway_key.py" --fnos-install
VENV="${TRIM_PKGVAR}/venv"
if [ ! -x "${VENV}/bin/python" ]; then
    "${PY_BIN}" -m venv "${VENV}"
fi
PIP="${VENV}/bin/pip"
if ! "${PIP}" install --disable-pip-version-check --no-cache-dir \
    -r "${TRIM_APPDEST}/requirements.txt" \
    -r "${TRIM_APPDEST}/engine-requirements.txt"; then
    "${PIP}" install --disable-pip-version-check --no-cache-dir \
        -i https://pypi.tuna.tsinghua.edu.cn/simple \
        -r "${TRIM_APPDEST}/requirements.txt" \
        -r "${TRIM_APPDEST}/engine-requirements.txt"
fi
"${VENV}/bin/python" -B "${TRIM_APPDEST}/gateway_key.py" --sync-accessible-native || true
exit 0
"""
        _write_exec(pkg / 'cmd' / 'install_callback', setup_venv)
        _write_exec(pkg / 'cmd' / 'upgrade_callback', setup_venv)
        _write_exec(
            pkg / 'cmd' / 'config_callback',
            '#!/bin/bash\n'
            'set -euo pipefail\n'
            'VENV_PY="${TRIM_PKGVAR}/venv/bin/python"\n'
            'if [ -x "${VENV_PY}" ]; then\n'
            '    "${VENV_PY}" -B "${TRIM_APPDEST}/gateway_key.py" --sync-accessible-native || true\n'
            'fi\n'
            'exit 0\n',
        )
        _write_exec(
            pkg / 'cmd' / 'main',
            r"""#!/bin/bash
set -euo pipefail
LOG_FILE="${TRIM_PKGVAR}/info.log"
PID_FILE="${TRIM_PKGVAR}/app.pid"
VENV_PY="${TRIM_PKGVAR}/venv/bin/python"

check_process() {
    [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null
}

status() {
    if [ -r "${PID_FILE}" ]; then
        pid=$(tr -d '[:space:]' < "${PID_FILE}")
        if check_process "${pid}"; then
            return 0
        fi
        rm -f "${PID_FILE}"
    fi
    return 1
}

start_process() {
    if status; then
        return 0
    fi
    "${VENV_PY}" -B "${TRIM_APPDEST}/native_boot.py" >> "${LOG_FILE}" 2>&1 &
    pid=$!
    printf "%s" "${pid}" > "${PID_FILE}"
    for _ in 1 2 3 4 5 6; do
        sleep 0.5
        if ! check_process "${pid}"; then
            rm -f "${PID_FILE}"
            return 1
        fi
        if [ -S "${TRIM_APPDEST}/app.sock" ]; then
            return 0
        fi
    done
    if ! check_process "${pid}"; then
        rm -f "${PID_FILE}"
        return 1
    fi
    return 0
}

stop_process() {
    if [ -r "${PID_FILE}" ]; then
        pid=$(tr -d '[:space:]' < "${PID_FILE}")
        if check_process "${pid}"; then
            kill -TERM "${pid}" 2>/dev/null || true
            for _ in $(seq 1 10); do
                check_process "${pid}" || break
                sleep 1
            done
            if check_process "${pid}"; then
                kill -KILL "${pid}" 2>/dev/null || true
            fi
        fi
        rm -f "${PID_FILE}"
    fi
    return 0
}

case "${1:-}" in
    start) start_process ;;
    stop) stop_process ;;
    status) status ;;
    *) exit 1 ;;
esac
""",
        )

        subprocess.run([str(FNPACK), 'build', '--nosign'], cwd=pkg, check=True)
        built_fpk = pkg / f'{args.app_id}.fpk'
        dest = BUILD / f'{args.app_id}-native-{args.version}.fpk'
        shutil.copy2(built_fpk, dest)
        size_mb = dest.stat().st_size / (1024 * 1024)
        print(f'NATIVE_FPK_OK: {dest} ({size_mb:.2f} MB)')


if __name__ == '__main__':
    main()
