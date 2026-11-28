#!/usr/bin/env sh
# Build the sdist and the wheel the way a release does and fail unless BOTH contain the built web UI and the agent kit,
# the wheel built straight from the tree and the one `uv build` makes from the sdist. Then install the wheel into a
# throwaway environment (no Node needed there) and check that `serve` answers `/` with the UI.
# Run scripts/build_ui.sh first (without it the build hook builds the UI itself, which needs Node).
set -eu
cd "$(dirname "$0")/.."
rm -rf dist
uv build >/dev/null                      # the sdist, then the wheel built from it
wheel=$(ls dist/*.whl)
sdist=$(ls dist/*.tar.gz)
need() { # listing, file
  grep -q "$2" "$1" || { echo "missing from $3: $2" >&2; exit 1; }
}
unzip -l "$wheel" > dist/.wheel.lst
tar -tzf "$sdist" > dist/.sdist.lst
for f in resink_catalog/static/index.html resink_catalog/static/favicon.svg \
  resink_catalog/agent_kit/claude/skills/data-interview/SKILL.md resink_catalog/agent_kit/codex/prompts/table-tidy-up.md; do
  need dist/.wheel.lst "$f" "the wheel"
  need dist/.sdist.lst "$f" "the sdist"
done
grep -q "resink_catalog/static/assets/.*\.js" dist/.wheel.lst || { echo "missing JS bundle in the wheel" >&2; exit 1; }
grep -q "resink_catalog/static/assets/.*\.js" dist/.sdist.lst || { echo "missing JS bundle in the sdist" >&2; exit 1; }
# a wheel built straight from the tree (not through the sdist) has it too
mkdir dist/direct && uv build --wheel -o dist/direct >/dev/null
unzip -l dist/direct/*.whl | grep -q "resink_catalog/static/index.html" || { echo "direct wheel misses the UI" >&2; exit 1; }
rm -rf dist/direct dist/.wheel.lst dist/.sdist.lst
# install the wheel where no Node exists and serve
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
uv venv -q "$tmp/venv"
VIRTUAL_ENV="$tmp/venv" uv pip install -q "$wheel"
"$tmp/venv/bin/resink-catalog" serve --port 0 --no-browser --home "$tmp/home" > "$tmp/serve.log" 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true; rm -rf "$tmp"' EXIT
n=0
until grep -q "http://127.0.0.1:[0-9]*" "$tmp/serve.log" 2>/dev/null; do
  n=$((n + 1)); [ "$n" -lt 200 ] || { echo "serve did not start:" >&2; cat "$tmp/serve.log" >&2; exit 1; }
  sleep 0.1
done
url=$(grep -o "http://127.0.0.1:[0-9]*" "$tmp/serve.log" | head -1)
"$tmp/venv/bin/python" - "$url" <<'PY'
import sys, urllib.request
html = urllib.request.urlopen(sys.argv[1] + "/").read().decode()
assert "not built" not in html and "<script" in html, html[:300]
print("ok: the installed wheel serves the web UI")
PY
echo "ok: $wheel and $sdist contain the web UI and the agent kit"
