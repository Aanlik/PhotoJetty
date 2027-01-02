"""Build the pure native (non-Docker) fnOS FPK declaring install_dep_apps = python312."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tarfile
import tomllib

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / '.build'


def _render_rounded_icon(src: Image.Image, size: int, radius: int, dest: Path) -> None:
    resized = src.resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new('L', (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    out.paste(resized, (0, 0), mask)
    out.save(dest, format='PNG')


def _render_icons(logo_png: Path, out64: Path, out256: Path) -> None:
    with Image.open(logo_png) as img:
        rgba = img.convert('RGBA')
        _render_rounded_icon(rgba, 256, 56, out256)
        _render_rounded_icon(rgba, 64, 14, out64)


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding='utf-8')
    os.chmod(path, 0o755)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', default=runpy.run_path(str(ROOT / 'app/deployment.py'))['APP_VERSION'], help='Semantic version X.Y.Z')
    parser.add_argument('--app-id', default='photojetty', help='fnOS appname')
    parser.add_argument(
        '--fnpack',
        default=os.environ.get('FNPACK_BIN') or str(BUILD / 'fnpack'),
        help='Path to fnpack binary',
    )
    parser.add_argument('--signed', action='store_true', help='Sign using the fnpack developer certificate')
    parser.add_argument('--channel', choices=('store', 'sideload'),
                        help='Update channel. Defaults to store for signed builds, sideload otherwise.')
    args = parser.parse_args()
    store = (args.channel or ('store' if args.signed else 'sideload')) == 'store'
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        parser.error('--version must be X.Y.Z')
    if not re.fullmatch(r'[a-z][a-z0-9]{2,31}', args.app_id):
        parser.error('--app-id must be lowercase alphanumeric')
    fnpack = Path(args.fnpack).resolve()
    if not fnpack.is_file():
        raise SystemExit(f'fnpack not found at {fnpack}')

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

    description = ''.join((ROOT / 'docs/fnos/app-introduction.html').read_text(encoding='utf-8').splitlines())
    notes_path = ROOT / 'docs' / 'fnos' / 'changelog' / f'{args.version}.txt'
    changelog = ''
    if notes_path.is_file():
        notes = ' '.join(line.strip() for line in notes_path.read_text(encoding='utf-8').splitlines() if line.strip())
        if notes:
            changelog = f'changelog             = {notes}\n'

    with TemporaryDirectory(dir=BUILD) as tmp:
        subprocess.run([str(fnpack), 'create', args.app_id, '--template', 'native'], cwd=tmp, check=True)
        pkg = Path(tmp) / args.app_id
        app_dir = pkg / 'app'
        for junk in pkg.rglob('.DS_Store'):
            junk.unlink()

        (pkg / 'manifest').write_text(
            f"""appname               = {args.app_id}
version               = {args.version}
display_name          = PhotoJetty - iCloud 相册备份
desc                  = {description}
{changelog}platform              = x86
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
            'SHARED_ARCHIVE = False\n'
            'NATIVE_HOST = True\nNO_DEFAULT_SHARE = True\n'
            f'FNOS_STORE = {store!r}\n'
            f'APP_VERSION = {args.version!r}\nGATEWAY_PREFIX = {("/app/" + args.app_id)!r}\n',
            encoding='utf-8',
        )
        shutil.copytree(ROOT / 'engine' / 'src', app_dir / 'engine' / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
        shutil.copy2(ROOT / 'engine' / 'LICENSE.md', app_dir / 'ENGINE_LICENSE.md')
        shutil.copy2(ROOT / 'LICENSE', app_dir / 'LICENSE')
        shutil.copy2(ROOT / 'requirements.txt', app_dir / 'requirements.txt')
        (app_dir / 'engine-requirements.txt').write_text('\n'.join(deps) + '\n', encoding='utf-8')
        shutil.copy2(ROOT / 'deploy' / 'gateway_key.py', app_dir / 'gateway_key.py')
        shutil.copy2(HERE / 'native_boot.py', app_dir / 'native_boot.py')
        shutil.copy2(HERE / 'probe.py', app_dir / 'probe.py')
        shutil.copy2(HERE / 'runtime_path.sh', app_dir / 'runtime_path.sh')
        shutil.copy2(HERE / 'prune_envs.py', app_dir / 'prune_envs.py')
        _write_exec(app_dir / 'sync.sh', (HERE / 'sync.sh').read_text())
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
                            'title': 'iCloud 相册备份',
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

        # Resource config: no default shared folder created; users authorize NAS folders via fnOS App Permissions
        (pkg / 'config' / 'resource').write_text('{}\n', encoding='utf-8')
        (pkg / 'config' / 'privilege').write_text(
            json.dumps({'defaults': {'run-as': 'package'}}, indent=2) + '\n',
            encoding='utf-8',
        )

        setup_venv = (HERE / 'setup_venv.sh').read_text(encoding='utf-8')
        _write_exec(pkg / 'cmd' / 'install_callback', setup_venv)
        _write_exec(pkg / 'cmd' / 'upgrade_callback', setup_venv)
        _write_exec(pkg / 'cmd' / 'config_callback', (HERE / 'sync.sh').read_text())
        _write_exec(app_dir / 'service.sh', (HERE / 'main.sh').read_text())
        _write_exec(pkg / 'cmd' / 'main', '#!/bin/bash\nexec "${TRIM_APPDEST}/service.sh" "$@"\n')

        build_cmd = [str(fnpack), 'build']
        if not args.signed:
            build_cmd.append('--nosign')
        subprocess.run(build_cmd, cwd=pkg, check=True)
        built_fpk = pkg / f'{args.app_id}.fpk'
        if args.signed:
            with tarfile.open(built_fpk) as archive:
                names = {str(Path(n)) for n in archive.getnames()}
            if not {'META-INF/signature.json', 'META-INF/checksums.json', 'META-INF/developer.crt'} <= names:
                raise SystemExit('fnpack 未生成签名包；请检查开发者证书与 fnpack 版本')
        # Keep the existing signed store and unsigned sideload filenames.
        suffix = ('-signed' if store else '-sideload-signed') if args.signed else ('-store-test' if store else '')
        dest = BUILD / f'{args.app_id}-native-{args.version}{suffix}.fpk'
        shutil.copy2(built_fpk, dest)
        size_mb = dest.stat().st_size / (1024 * 1024)
        print(f'NATIVE_FPK_OK: {dest} ({size_mb:.2f} MB)')


if __name__ == '__main__':
    main()
