#!/bin/sh
# Usage: PYTHON=/path/to/test-venv/bin/python tests/run_upstream_engine.sh /path/to/upstream-git
# Write only synthetic fixtures in the temporary directory; never use a production album.
set -eu
repo=${1:?supply a local icloudpd git repository containing v1.37.0}
root=$(cd "$(dirname "$0")/.." && pwd)
python=$(command -v "${PYTHON:-python3}")
python="$(cd "$(dirname "$python")" && pwd)/$(basename "$python")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$repo" archive -o "$work/upstream.tar" 3801d2676c32f8c173c92e64026a8ce4e97cb677 tests scripts/check_pr_description .github/pull_request_template.md
cd "$work"
tar -xf upstream.tar
ln -s "$root/engine/src" src
export PYTHONPATH="$work/src:$work:$root"
unset PHOTOJETTY_SUMMARY_PATH PHOTOJETTY_INVENTORY PHOTOJETTY_RETRY_FD PHOTOJETTY_REBUILD_BASELINE
export PYTHONDONTWRITEBYTECODE=1
# Report unchanged upstream assertions, including known semantic differences.
status=0
"$python" -m pytest -q --tb=short -rfs --doctest-modules tests src || status=$?
"$python" -m pytest -q --tb=short -rfs "$root/tests/upstream" || exit $?
exit "$status"
