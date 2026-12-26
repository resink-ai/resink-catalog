#!/bin/sh
# Sets the version everywhere it lives: pyproject.toml, the engine (src/resink_catalog/__init__.py), uv.lock, and the
# web UI's package.json and package-lock.json; and the top section of CHANGELOG.md, when it is "Unreleased" or the
# version being replaced. The desktop app and its installers take it from pyproject.toml when they are built
# (desktop/build-app.sh), so they need no change. tests/test_version.py checks that all agree.
# Usage: scripts/set_version.sh 0.1.0
set -eu
v=${1:?usage: scripts/set_version.sh VERSION (for example 0.1.0)}
case $v in
  *[!0-9.]* | .* | *. | *..*) echo "not a version of the form 0.1.0: $v" >&2; exit 2 ;;
esac
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
old=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
top=$(grep -m1 '^## ' CHANGELOG.md)
if [ "$top" = "## Unreleased" ] || [ "$top" = "## $old" ]; then
  awk -v v="$v" '!done && /^## / { print "## " v; done = 1; next } { print }' CHANGELOG.md > CHANGELOG.md.new
  mv CHANGELOG.md.new CHANGELOG.md
fi
sed -i.bak "s/^version = \".*\"/version = \"$v\"/" pyproject.toml && rm pyproject.toml.bak
sed -i.bak "s/^__version__ = \".*\"/__version__ = \"$v\"/" src/resink_catalog/__init__.py && rm src/resink_catalog/__init__.py.bak
(cd web && npm version "$v" --no-git-tag-version --allow-same-version >/dev/null)
uv lock --offline >/dev/null 2>&1 || uv lock >/dev/null  # only the project's own entry changes
echo "version $v set; check with: uv run pytest tests/test_version.py"
