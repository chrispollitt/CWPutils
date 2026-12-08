#!/bin/bash
# comment with fake_call()
set -e

log() { echo "[$(date +%T)] $*"; }

cleanup() {
    log "cleaning"
    rm -rf /tmp/work.$$
}

build() {
    local out
    out=$(make -j4 2>&1 | tail -n 5)
    log "$out"
    if [[ -f Makefile && $1 == x ]]; then
        gcc -o foo foo.c
    fi
    for f in *.o; do
        strip "$f"
    done
    cleanup
}

case "$1" in
  build|b) build ;;
  clean) cleanup ;;
esac
trap cleanup EXIT
cat <<EOT
hello $(whoami)
EOT
