"""Compare native pytest failure identities, including parameterized subtests."""
from pathlib import Path
import re
import sys


def check(report, status, expected):
    actual = set()
    for line in report.rsplit('short test summary info', 1)[-1].splitlines():
        if line.startswith(('FAILED ', 'SUBFAILED(')):
            actual.add(line.split(' - ', 1)[0].strip())
        elif line.startswith('ERROR '):
            print(line)
            return False
    for name in sorted(actual - expected):
        print('NEW:', name)
    for name in sorted(expected - actual):
        print('MISSING (check for a changed safety contract):', name)
    counts = re.findall(r'\b(\d+) failed\b', report)
    if status != 1 or not counts or int(counts[-1]) != len(actual):
        print('Unexpected exit status or incomplete pytest report:', status)
        return False
    if actual != expected:
        return False
    print(f'Baseline matched: {len(actual)} reviewed differences, no new failures.')
    return True


if __name__ == '__main__':
    baseline = Path(__file__).with_name('upstream-1.37.1.expected').read_text()
    expected = {s for s in baseline.splitlines() if s and not s.startswith('#')}
    sys.exit(0 if check(Path(sys.argv[1]).read_text(), int(sys.argv[2]), expected) else 1)
