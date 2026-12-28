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
        assert not list(var.glob('.previous-venv.*')) and not (old.parent/'bin/pip').exists()
    print('PASS: packaged upgrade callback restored original environment after pip failure')

if __name__=='__main__':
    test_callback(sys.argv[1])
