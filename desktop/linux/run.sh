#!/usr/bin/env bash
# The Linux desktop app, built and checked in Docker (no Rust, WebKitGTK or Xvfb needed on the host):
#   desktop/linux/run.sh [all|build|test|clean]
# Output in $DESKTOP_WORK (default /tmp/resink-desktop-work): the engine, the .deb files, results-linux/.
# `clean` removes this script's containers, images and volumes (resink-desktop-*) and nothing else.
# RUNS (default 5) and IDLE (seconds, default 30) set how often start times are measured and how long memory waits.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
work=${DESKTOP_WORK:-/tmp/resink-desktop-work}
limits=(--cpus "${DESKTOP_CPUS:-6}" --memory "${DESKTOP_MEMORY:-12g}")
volumes=(resink-desktop-target resink-desktop-cargo resink-desktop-npm resink-desktop-uv)

build() {
  docker build -q -t resink-desktop-build:latest -f "$here/Dockerfile.build" "$here"
  for v in "${volumes[@]}"; do docker volume create "$v" >/dev/null; done
  mkdir -p "$work"
  docker run --rm --name resink-desktop-builder "${limits[@]}" -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
    -e CARGO_TARGET_DIR=/cache/target -e CARGO_BUILD_JOBS="${DESKTOP_CPUS:-6}" -e DESKTOP_TEST_VERSION="${DESKTOP_TEST_VERSION:-}" \
    -v "$repo":/src:ro -v "$work":/out -v resink-desktop-target:/cache/target \
    -v resink-desktop-cargo:/opt/cargo/registry -v resink-desktop-npm:/root/.npm -v resink-desktop-uv:/root/.cache/uv \
    resink-desktop-build:latest /src/desktop/linux/build-in-container.sh
}

test_() {
  docker build -q -t resink-desktop-test:latest -f "$here/Dockerfile.test" "$here"
  docker rm -f resink-desktop-test >/dev/null 2>&1 || true
  docker run -d --name resink-desktop-test "${limits[@]}" --shm-size 1g -v "$work":/work -v "$repo/desktop":/desktop:ro \
    resink-desktop-test:latest sleep infinity >/dev/null
  local a b
  a=$(cd "$work" && ls -d app-* | sort -V | head -1) b=$(cd "$work" && ls -d app-* | sort -V | tail -1)
  docker exec resink-desktop-test bash -c "dpkg -i /work/$a/*.deb >/dev/null && chown -R tester /work"
  local code=0
  # DESKTOP_PREVIOUS: an earlier test build's .deb (in $work); the upgrade from it must keep the data
  if [ "${ONLY:-}" != offline ]; then
    docker exec -u tester -e RUNS="${RUNS:-5}" -e IDLE="${IDLE:-30}" -e ONLY="${ONLY:-}" -e APP_A="$a" -e APP_B="$b" \
      -e PREVIOUS="${DESKTOP_PREVIOUS:-}" \
      resink-desktop-test /desktop/linux/test-in-container.sh || code=$?
  fi
  docker exec resink-desktop-test bash -c 'chown -R '"$(id -u):$(id -g)"' /work'
  docker rm -f resink-desktop-test >/dev/null
  if [ -z "${ONLY:-}" ] || [ "${ONLY:-}" = offline ]; then offline || code=$?; fi
  echo "results: $work/results-linux/results.json, screenshots in $work/results-linux/screens"
  return $code
}

# The installed app in a container with no network at all (`--network none`: only a loopback device), from its very
# first start: the A files give 3 orders and 6.00 (checks.py, check_offline). Results in results-linux/offline/.
offline() {
  docker rm -f resink-desktop-offline >/dev/null 2>&1 || true
  docker run -d --name resink-desktop-offline --network none "${limits[@]}" --shm-size 1g -v "$work":/work \
    -v "$repo/desktop":/desktop:ro resink-desktop-test:latest sleep infinity >/dev/null
  local a b code=0
  a=$(cd "$work" && ls -d app-* | sort -V | head -1) b=$(cd "$work" && ls -d app-* | sort -V | tail -1)
  docker exec resink-desktop-offline bash -c "dpkg -i /work/$a/*.deb >/dev/null && chown -R tester /work"
  docker exec -u tester -e ONLY=offline -e OUT=/work/results-linux/offline -e APP_A="$a" -e APP_B="$b" \
    resink-desktop-offline /desktop/linux/test-in-container.sh || code=$?
  docker exec resink-desktop-offline bash -c 'chown -R '"$(id -u):$(id -g)"' /work'
  docker rm -f resink-desktop-offline >/dev/null
  echo "offline results: $work/results-linux/offline/results.json"
  return $code
}

clean() {
  docker rm -f resink-desktop-builder resink-desktop-test resink-desktop-offline >/dev/null 2>&1 || true
  docker rmi resink-desktop-build:latest resink-desktop-test:latest >/dev/null 2>&1 || true
  docker volume rm "${volumes[@]}" >/dev/null 2>&1 || true
}

case "${1:-all}" in
  build) build ;;
  test) test_ ;;
  clean) clean ;;
  all) build && test_ ;;
  *) echo "usage: $0 [all|build|test|clean]" >&2; exit 2 ;;
esac
