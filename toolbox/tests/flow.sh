#!/bin/bash
helper() { echo h; }
other() { echo o; }
trap_it() { echo trapped; }
unused() { echo u; }
trap 'trap_it' EXIT
if [ -f x ]; then
  helper
elif [ -d y ]; then
  other
else
  ls
fi
for i in 1 2; do
  date
done
test -f z && cat z || echo none
case "$1" in
  a) pwd ;;
  b) uptime; exit 1; whoami ;;
esac
exit 0
hostname
