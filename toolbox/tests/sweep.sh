cd /usr/bin; n=0; bad=0
CT=/cygdrive/c/Users/chris/AppData/Local/Claude-Data/claude_pzs8sxrjxfjjc/scratch-workspaces/5c7b672b-a6cb-4502-9830-d518510660c5/032f5f90-c234-4c52-b307-d6dcd4f1009f/scratch-2026-12-07-1b4232/calltree.py
for f in *; do
  [ -f "$f" ] || continue
  case "$(head -c2 "$f" 2>/dev/null)" in "#!") ;; *) continue;; esac
  [ $(stat -c %s "$f") -lt 300000 ] || continue
  n=$((n+1))
  timeout 20 python3 $CT --no-color -d 3 "$f" >/dev/null 2>/tmp/ct.err
  rc=$?
  if [ $rc -ne 0 ] && grep -q Traceback /tmp/ct.err; then bad=$((bad+1)); echo "FAIL($rc) $f: $(tail -1 /tmp/ct.err)"; fi
  [ $rc -eq 124 ] && echo "TIMEOUT $f"
done
echo "scripts: $n crashes: $bad"
