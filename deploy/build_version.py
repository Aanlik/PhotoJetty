"""Apply the selected release version to a staged deployment module, never the checkout."""
import re
import sys
from pathlib import Path


def stamp(module: Path, version: str) -> None:
    source = module.read_text(encoding='utf-8')
    match = re.search(r"^APP_VERSION = '([0-9]+\.[0-9]+\.[0-9]+)'$", source, re.M)
    if not match or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version or match[1]):
        raise ValueError('expected a numeric X.Y.Z application version')
    if version:
        module.write_text(source[:match.start(1)] + version + source[match.end(1):], encoding='utf-8')


if __name__ == '__main__':
    stamp(Path(sys.argv[1]), sys.argv[2])
