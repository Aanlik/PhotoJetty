#!/bin/sh
# Usage: PYTHON=/path/to/test-venv/bin/python tests/run_upstream_engine.sh /path/to/upstream-git [--check-baseline]
# Write only synthetic fixtures in the temporary directory; never use a production album.
set -eu
repo=${1:?supply a local icloudpd git repository containing v1.37.1}
root=$(cd "$(dirname "$0")/.." && pwd)
python=$(command -v "${PYTHON:-python3}")
python="$(cd "$(dirname "$python")" && pwd)/$(basename "$python")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$repo" archive -o "$work/upstream.tar" fe65bc4d62053e95157395453b33d0193de45e1f tests npm scripts/build_bin1 scripts/check_pr_description .github/pull_request_template.md
cd "$work"
tar -xf upstream.tar
ln -s "$root/engine/src" src
export PYTHONPATH="$work/src:$work:$root" TZ=Etc/UTC
unset PHOTOJETTY_SUMMARY_PATH PHOTOJETTY_INVENTORY PHOTOJETTY_RETRY_FD PHOTOJETTY_REBUILD_BASELINE
export PYTHONDONTWRITEBYTECODE=1
# Report unchanged upstream assertions, including known semantic differences.
status=0
"$python" -m pytest -q --color=no --tb=short -rfs --doctest-modules tests src >"$work/results" 2>&1 || status=$?
cat "$work/results"
if [ "${2:-}" = --check-baseline ]; then
    raw=$status
    status=0
    "$python" "$root/tests/check_upstream.py" "$work/results" "$raw" || status=$?
fi
"$python" -m pytest -q --tb=short -rfs "$root/tests/upstream" || exit $?
exit "$status"
