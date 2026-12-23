#!/usr/bin/env bash
# Desktop packaging trial, Linux, one command:  desktop-trial/run.sh [all|build|test|clean]
# Everything runs in Docker (no Rust, WebKitGTK or Xvfb needed on the host), limited to 6 CPUs and 12 GiB.
# Output: $LCTRIAL_WORK (default /tmp/lctrial-work): engine folders, .deb/.AppImage builds, results-linux/.
# `clean` removes the trial's containers, images and volumes (lctrial-*) and nothing else.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)
work=${LCTRIAL_WORK:-/tmp/lctrial-work}
limits=(--cpus "${LCTRIAL_CPUS:-6}" --memory "${LCTRIAL_MEMORY:-12g}")
volumes=(lctrial-target lctrial-cargo-reg lctrial-npm lctrial-uv)

build() {
  docker build -q -t lctrial-build:latest -f "$here/docker/Dockerfile.build" "$here/docker"
  docker build -q -t lctrial-test:latest -f "$here/docker/Dockerfile.test" "$here/docker"
  for v in "${volumes[@]}"; do docker volume create "$v" >/dev/null; done
  mkdir -p "$work"
  docker run --rm --name lctrial-builder "${limits[@]}" -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
    -v "$repo":/src:ro -v "$work":/out -v lctrial-target:/cache/target -v lctrial-cargo-reg:/opt/cargo/registry \
    -v lctrial-npm:/root/.npm -v lctrial-uv:/root/.cache/uv lctrial-build:latest /src/desktop-trial/docker/build-all.sh
}

test_() {
  docker rm -f lctrial-test >/dev/null 2>&1 || true
  docker run -d --name lctrial-test "${limits[@]}" --shm-size 1g -v "$work":/work -v "$here":/trial:ro \
    lctrial-test:latest sleep infinity >/dev/null
  docker exec lctrial-test bash -c 'dpkg -i /work/app-pyi-0.1.0/*.deb >/dev/null && chown -R tester /work'
  docker exec -u tester -e RUNS="${RUNS:-5}" -e IDLE="${IDLE:-30}" -e ONLY="${ONLY:-}" lctrial-test /trial/tests/in_container.sh
  # the second engine layout (relocatable Python), engine-only checks, from its own .deb unpacked
  docker exec -u tester lctrial-test bash -c '
    rm -rf /tmp/pbs && dpkg-deb -x /work/app-pbs-0.1.0/*.deb /tmp/pbs &&
    python3 /trial/tests/checks.py --app /tmp/pbs/usr/bin/resink-catalog-desktop \
      --engine-dir "/tmp/pbs/usr/lib/Resink Catalog/engine" --install-dir "/tmp/pbs/usr/lib/Resink Catalog" \
      --installers /work/app-pbs-0.1.0/*.deb --fixtures /work/fixtures --out /work/results-linux-pbs \
      --only sizes,selfcheck,engine --runs '"${RUNS:-5}"' || true'
  docker exec lctrial-test bash -c 'chown -R '"$(id -u):$(id -g)"' /work'
  docker rm -f lctrial-test >/dev/null
  echo "results: $work/results-linux/results.json, $work/results-linux-pbs/results.json, screenshots in $work/results-linux/screens"
}

clean() {
  docker rm -f lctrial-builder lctrial-test >/dev/null 2>&1 || true
  docker rmi lctrial-build:latest lctrial-test:latest >/dev/null 2>&1 || true
  docker volume rm "${volumes[@]}" >/dev/null 2>&1 || true
}

case "${1:-all}" in
  build) build ;;
  test) test_ ;;
  clean) clean ;;
  all) build && test_ ;;
  *) echo "usage: $0 [all|build|test|clean]" >&2; exit 2 ;;
esac
