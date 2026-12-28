"""Force a dependency-install failure in the signed upgrade callback, offline."""
import os
from pathlib import Path
import subprocess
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
        assert not (var/'.previous-venv').exists() and not (old.parent/'bin/pip').exists()
    print('PASS: packaged upgrade callback restored original environment after pip failure')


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
        run()
        (var/'venv/receipt').write_text('keep on code-only upgrade')
        run()
        assert (var/'venv/receipt').is_file()
        assert (var/'calls').read_text().splitlines()==['install','sync','sync']
        (root/'engine-requirements.txt').write_text('changed')
        run()
        assert (var/'.previous-venv/receipt').is_file()
        assert not (var/'venv/receipt').exists()
        assert (var/'calls').read_text().splitlines()==['install','sync','sync','install','sync']
    print('PASS: code-only upgrade reuses environment; changed dependencies stage a replacement')


if __name__=='__main__':
    test_callback(sys.argv[1])
    test_reuse_and_rebuild(sys.argv[1])
