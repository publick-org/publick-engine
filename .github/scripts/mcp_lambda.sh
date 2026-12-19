#!/usr/bin/env bash
# Builds the meetings MCP server's package for AWS Lambda (pipeline/meetings_lambda.py, docs/mcp.md): the locked
# requirements-mcp-lambda.txt, installed by hash for the function's platform (Python 3.12 on arm64 with glibc 2.34,
# Amazon Linux 2023's; binary wheels only), and the server's modules, compiled for Python 3.12, in one zip. Run it with Python 3.12, whose bytecode the
# runtime reads.
#
#   bash .github/scripts/mcp_lambda.sh dist/mcp-lambda.zip
set -euo pipefail

out=$(realpath -m "${1:?the zip to write}")
cd "$(dirname "$0")/../.."
python=${PYTHON:-python}
"$python" -c 'import sys; assert sys.version_info[:2] == (3, 12), f"Python 3.12, not {sys.version}"'

build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT

"$python" -m pip install --quiet --no-deps --require-hashes --only-binary=:all: --no-compile \
  --platform manylinux_2_34_aarch64 --platform manylinux_2_28_aarch64 --platform manylinux2014_aarch64 \
  --implementation cp --python-version 3.12 \
  --target "$build" -r requirements-mcp-lambda.txt
# The server needs no command-line scripts.
rm -rf "$build/bin"

mkdir "$build/pipeline"
# What pipeline.meetings_lambda imports, and the state search functions (pipeline.state_search_lambda), which
# run from the same package. (pipeline/__init__.py imports request_log only when PUBLICK_REQUEST_LOG is
# set, which the function never is.)
for f in __init__.py meetings_query.py archive_query.py document_search.py meetings_mcp.py meetings_lambda.py \
    coverage_query.py archive_coverage.py state_query.py state_search_lambda.py changes_query.py; do
  cp "pipeline/$f" "$build/pipeline/$f"
done

# Compiled, so a cold start doesn't compile it each time (the function's folder can't be written). Checked by
# hash, not by time: a zip keeps times only to two seconds, which would make some of it look stale.
"$python" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$build"
mkdir -p "$(dirname "$out")"
rm -f "$out"
(cd "$build" && find . -type f | LC_ALL=C sort | zip -q -X -@ "$out")
echo "Built $out: $(du -h "$out" | cut -f1), sha256 $(sha256sum "$out" | cut -d' ' -f1)"
