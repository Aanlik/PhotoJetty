"""Force a dependency-install failure in the signed upgrade callback, offline."""
import io
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory


def test_callback(fpk):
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
        callback=pkg.extractfile('cmd/upgrade_callback').read().decode()
        script=callback.replace('/var/apps/python312/target/bin/python3',str(fake))
        assert script!=callback
        result=subprocess.run(['bash','-c',script],env=dict(os.environ,TRIM_APPDEST=str(root),
                              TRIM_PKGVAR=str(var)),timeout=10)
        assert result.returncode==17 and old.read_text()=='original environment'
        assert not list((var/'python-envs').iterdir())
        assert not (root/'.pj-python-env').exists()
    print('PASS: packaged upgrade callback preserved original environment after pip failure')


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
    test_callback(sys.argv[1])
    test_reuse_and_rebuild(sys.argv[1])
