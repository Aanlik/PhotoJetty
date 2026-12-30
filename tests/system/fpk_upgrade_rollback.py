"""Exercise the packaged install/upgrade callbacks offline."""
import argparse
import io
import os
from pathlib import Path
import re
import subprocess
import shutil
import tarfile
from tempfile import TemporaryDirectory


def test_callback(fpk, callback_name):
    with TemporaryDirectory() as work, tarfile.open(fpk) as pkg:
        root=Path(work)
        var=root/'var'
        old=var/'venv/sentinel'
        old.parent.mkdir(parents=True)
        old.write_text('original environment')
        fake=root/'python'
        fake.write_text("""#!/bin/sh
if [ "$1" = '-m' ] && [ "$2" = 'venv' ]; then
    mkdir -p "$3/bin"
    printf '#!/bin/sh\\nexit 17\\n' > "$3/bin/pip"
    chmod +x "$3/bin/pip"
fi
exit 0
""")
        fake.chmod(0o700)
        callback=pkg.extractfile('cmd/'+callback_name).read().decode()
        script=callback.replace('/var/apps/python312/target/bin/python3',str(fake))
        assert script!=callback
        error_log=root/'error'
        result=subprocess.run(['bash','-c',script],env=dict(os.environ,TRIM_APPDEST=str(root),
                              TRIM_PKGVAR=str(var),TRIM_TEMP_LOGFILE=str(error_log)),timeout=10)
        assert result.returncode==1 and old.read_text()=='original environment'
        assert '默认源和备用镜像均未能安装 Python 依赖' in error_log.read_text()
        assert not list((var/'python-envs').iterdir())
        assert not (root/'.pj-python-env').exists()
    print(f'PASS: {callback_name} reports dependency failure and keeps the original environment')


def test_key_failure(fpk, callback_name):
    with TemporaryDirectory() as work, tarfile.open(fpk) as pkg:
        root=Path(work)
        target, var, etc = (root/name for name in ('target','var','etc'))
        for path in (target,var,etc):
            path.mkdir()
        slot=var/'python-envs/env.original'
        slot.mkdir(parents=True)
        old=slot/'sentinel'
        old.write_text('original environment')
        selection=target/'.pj-python-env'
        selection.write_text(slot.name)
        key=etc/'photojetty-smtp'
        key.write_bytes(b'x'*32)
        fake=root/'python'
        fake.write_text("""#!/bin/sh
if [ "$3" = '--fnos-install' ]; then exit 19; fi
if [ "$1" = '-I' ]; then exit 0; fi
exit 88
""")
        fake.chmod(0o700)
        callback=pkg.extractfile('cmd/'+callback_name).read().decode()
        script=callback.replace('/var/apps/python312/target/bin/python3',str(fake))
        error_log=root/'error'
        result=subprocess.run(['bash','-c',script],env=dict(os.environ,TRIM_APPDEST=str(target),
                              TRIM_PKGVAR=str(var),TRIM_PKGETC=str(etc),TRIM_TEMP_LOGFILE=str(error_log)),timeout=10)
        assert result.returncode==1
        assert '邮件密钥初始化未完成' in error_log.read_text()
        assert list(slot.parent.iterdir()) == [slot]
        assert old.read_text()=='original environment' and selection.read_text()==slot.name
        assert key.read_bytes()==b'x'*32
    print(f'PASS: {callback_name} reports mail key failure and preserves the previous key and environment')


def test_packaged_deployment(fpk, channel, version=None):
    with tarfile.open(fpk) as pkg, tarfile.open(fileobj=io.BytesIO(pkg.extractfile('app.tgz').read())) as payload:
        deployment=payload.extractfile('app/deployment.py').read().decode()
        assert f'FNOS_STORE = {channel == "store"}' in deployment.splitlines()
        manifest=pkg.extractfile('manifest').read().decode()
        manifest_version=re.search(r'^version\s*=\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$',manifest,re.M)[1]
        assert f"APP_VERSION = '{manifest_version}'" in deployment.splitlines()
        if version is not None:
            assert manifest_version == version
    print(f'PASS: package version {manifest_version}, update channel {channel}')


def test_reuse_and_rebuild(fpk):
    with TemporaryDirectory() as work, tarfile.open(fpk) as pkg:
        root=Path(work)
        var=root/'var'; var.mkdir()
        fake=root/'python'
        fake.write_text("""#!/bin/bash
case "$*" in
    "-I -c import os,sys"*) echo test-runtime ;;
    "-m venv "*) mkdir -p "$3/bin"; cp "$0" "$3/bin/python"
      printf '#!/bin/bash\necho install >> "$TRIM_PKGVAR/calls"\n' > "$3/bin/pip"; chmod +x "$3/bin/pip" ;;
esac
exit 0
""")
        fake.chmod(0o700)
        for name in ('requirements.txt','engine-requirements.txt'):
            (root/name).write_text(name+' fixture')
        sync=root/'sync.sh'
        sync.write_text('#!/bin/bash\necho sync >> "$TRIM_PKGVAR/calls"\n'); sync.chmod(0o700)
        script=pkg.extractfile('cmd/upgrade_callback').read().decode()
        script=script.replace('/var/apps/python312/target/bin/python3',str(fake))
        env=dict(os.environ,TRIM_APPDEST=str(root),TRIM_PKGVAR=str(var))
        def run():
            subprocess.run(['bash','-c',script],env=env,timeout=10,check=True)
        def selection(app):
            return (app/'.pj-python-env').read_text().strip()

        run()
        original = selection(root)
        run()
        assert selection(root) == original
        assert (var/'calls').read_text().splitlines()==['install','sync','sync']

        # A new payload gets a different selection; rolling back the payload
        # picks up the old selection without touching the shared data.
        new = root/'new'
        new.mkdir()
        for name in ('requirements.txt','engine-requirements.txt','sync.sh'):
            shutil.copy2(root/name,new/name)
        (new/'engine-requirements.txt').write_text('changed')
        (var/'venv').mkdir()
        (var/'venv/receipt').write_text('legacy')
        (var/'.previous-venv').mkdir()
        (var/'.previous-venv/receipt').write_text('legacy rollback')
        new_env = dict(env, TRIM_APPDEST=str(new))
        sync_failure = new/'sync.sh'
        sync_failure.write_text('#!/bin/bash\nexit 19\n')
        result = subprocess.run(['bash','-c',script],env=new_env,timeout=10)
        assert result.returncode == 19
        assert not (new/'.pj-python-env').exists()
        assert sorted(p.name for p in (var/'python-envs').iterdir()) == [original]
        shutil.copy2(root/'sync.sh',sync_failure)
        subprocess.run(['bash','-c',script],env=new_env,timeout=10,check=True)
        replacement = selection(new)
        assert replacement != original
        # A second callback after an interrupted startup must be retryable.
        subprocess.run(['bash','-c',script],env=new_env,timeout=10,check=True)
        assert selection(new) == replacement
        with tarfile.open(fileobj=io.BytesIO(pkg.extractfile('app.tgz').read())) as payload:
            helper = next(m for m in payload.getmembers() if Path(m.name) == Path('runtime_path.sh'))
            probe = payload.extractfile(helper).read().decode()
        for payload_env, slot in ((new_env,replacement),(env,original)):
            resolved = subprocess.check_output(['bash','-c',probe],env=payload_env,text=True).strip()
            assert Path(resolved) == var/'python-envs'/slot/'bin/python'
            assert Path(resolved).is_file()
        assert (var/'venv/receipt').read_text() == 'legacy'
        assert (var/'.previous-venv/receipt').read_text() == 'legacy rollback'
        assert (var/'calls').read_text().splitlines()==['install','sync','sync','install','install','sync','sync']
    print('PASS: fresh setup, dependency reuse, interrupted retry, and payload rollback preserve each environment')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('fpk')
    parser.add_argument('--channel', choices=('store','sideload'), default='sideload')
    parser.add_argument('--version')
    args=parser.parse_args()
    test_packaged_deployment(args.fpk,args.channel,args.version)
    for callback in ('install_callback','upgrade_callback'):
        test_callback(args.fpk,callback)
        test_key_failure(args.fpk,callback)
    test_reuse_and_rebuild(args.fpk)
