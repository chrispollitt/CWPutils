"""Test suite for calltree (see ../calltree).

Every test writes a few throwaway sources into a temp directory and drives the real CLI, so
the whole path (language detection, extraction, classification, flags, rendering) is exercised.
Output is requested without colour, without file:line and in plain ASCII (so the result does not
depend on the console codepage) and assertions look at "name [flags]" line endings.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import run


def calltree(files, args=(), only=None):
    """Write `files` ({name: text}) to a temp dir and run calltree on `only` (default: all of them).
    Returns the completed process."""
    with tempfile.TemporaryDirectory() as d:
        for name, text in files.items():
            with open(os.path.join(d, name), "w", newline="\n") as fh:
                fh.write(text)
        targets = [os.path.join(d, n) for n in (only or files)]
        return run("calltree", ["--no-color", "--no-loc", "--ascii", "--no-check"] + list(args) + targets)


def lines(proc):
    return [ln.rstrip() for ln in proc.stdout.splitlines()]


def has(proc, text):
    """Is there an output line that ends with `text` (ignoring the tree drawing)?"""
    return any(ln.endswith(text) for ln in lines(proc))


class PythonTests(unittest.TestCase):
    SRC = '''import os, subprocess
class Greeter:
    def __init__(self):
        self.log("x")
    def log(self, m):
        print(m)
def fact(n):
    return 1 if n < 2 else n * fact(n - 1)
def helper(x):
    os.system("ls -l " + x)
    subprocess.check_output(["git", "status"])
    if x:
        fact(3)
    else:
        len(x)
    for i in x:
        print(i)
    return 1
    os.system("never")
def unused():
    print("nobody calls me")
def main():
    Greeter()
    helper("a")
if __name__ == "__main__":
    main()
'''

    def setUp(self):
        self.p = calltree({"t.py": self.SRC})

    def test_classification_and_methods(self):
        self.assertEqual(self.p.returncode, 0)
        self.assertTrue(has(self.p, "Greeter.__init__"))
        self.assertTrue(has(self.p, "Greeter.log"))
        self.assertTrue(has(self.p, "print"))
        self.assertTrue(has(self.p, "$ <'ls -l ' + x> [os.system]"))

    def test_system_command_text(self):
        self.assertTrue(any(ln.endswith("$ git status [subprocess.check_output]") for ln in lines(self.p)))

    def test_main_guard_is_not_conditional(self):
        self.assertTrue(has(self.p, "main"))
        self.assertFalse(any("main" in ln and "[?" in ln for ln in lines(self.p)))

    def test_conditional_flags(self):
        self.assertTrue(has(self.p, "fact [? if]"))
        self.assertTrue(has(self.p, "len [? else]"))
        self.assertTrue(has(self.p, "print [? loop]"))

    def test_recursion_marker_and_no_expansion(self):
        self.assertTrue(any("fact" in ln and "(recursive)" in ln for ln in lines(self.p)))

    def test_unreachable(self):
        self.assertTrue(any("never" in ln or "os.system" in ln for ln in lines(self.p)))
        self.assertTrue(any("[UNREACHABLE]" in ln for ln in lines(self.p)))

    def test_uncalled_function_is_flagged_as_extra_root(self):
        self.assertIn("unused [UNCALLED]", self.p.stdout)
        self.assertEqual(lines(self.p)[0], "t.py")

    def test_no_uncalled_hides_them(self):
        p = calltree({"t.py": self.SRC}, ["--no-uncalled"])
        self.assertNotIn("unused", p.stdout)


class CTests(unittest.TestCase):
    SRC = '''#include <stdio.h>
#include <stdlib.h>
static void a(void) {}
static void b(void) {}
static void unused(void) { a(); }
static int fib(int n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
int main(int argc, char **argv) {
    char *s = "not_a_call(x) { }";
    a();
    if (argc > 1) { b(); }
    printf("%d\\n", fib(5));
    system("ls -l /tmp");
    execlp("date", "date", "-u", (char *)0);
#if 0
    system("dead");
#endif
#ifdef DEBUG
    puts("dbg");
#endif
    return 0;
    a();
}
'''

    def setUp(self):
        self.p = calltree({"t.c": self.SRC})

    def test_root_is_main_and_calls_are_found(self):
        self.assertEqual(lines(self.p)[0], "main")
        self.assertTrue(has(self.p, "a"))
        self.assertTrue(has(self.p, "printf"))
        self.assertNotIn("not_a_call", self.p.stdout)

    def test_system_calls(self):
        self.assertTrue(has(self.p, "$ ls -l /tmp [system]"))
        self.assertTrue(has(self.p, "$ date -u [execlp]"))

    def test_flags(self):
        self.assertTrue(has(self.p, "b [? if]"))
        self.assertTrue(has(self.p, "puts [? #ifdef DEBUG]"))
        self.assertTrue(any("dead" in ln and "[UNREACHABLE]" in ln for ln in lines(self.p)))
        self.assertTrue(has(self.p, "a [UNREACHABLE]"))

    def test_recursion_and_uncalled(self):
        self.assertTrue(any("fib" in ln and "(recursive)" in ln for ln in lines(self.p)))
        self.assertIn("unused [UNCALLED]", self.p.stdout)

    LIB = "static void a(void) {}\nvoid f(void) { a(); }\n"

    def test_library_without_main_lists_uncalled_functions(self):
        p = calltree({"lib.c": self.LIB})
        self.assertEqual(p.returncode, 0)
        self.assertTrue(has(p, "f [UNCALLED]"))
        self.assertFalse(has(p, "a [UNCALLED]"))      # only reached through f

    def test_nothing_to_show_gives_status_1(self):
        p = calltree({"lib.c": self.LIB}, ["--no-uncalled"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("nothing to show", p.stderr)
        self.assertEqual(p.stdout.strip(), "")


class BashTests(unittest.TestCase):
    SRC = '''#!/bin/bash
helper() { echo h; }
other() { echo o; }
onerr() { echo trapped; }
unused() { echo u; }
trap 'onerr' EXIT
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
x=$(uname -n)
make 2>&1 | tail -n 5 > out.log   # comment fake_call
exit 0
hostname
'''

    def setUp(self):
        self.p = calltree({"t.sh": self.SRC})

    def test_function_builtin_and_command(self):
        self.assertTrue(has(self.p, "helper [? if]"))
        self.assertTrue(has(self.p, "$ ls [? else]"))
        self.assertTrue(has(self.p, "echo"))                   # builtin: library, not a $ command
        self.assertFalse(any(ln.endswith("$ echo h") for ln in lines(self.p)))

    def test_flags(self):
        self.assertTrue(has(self.p, "other [? elif]"))
        self.assertTrue(has(self.p, "$ date [? loop]"))
        self.assertTrue(has(self.p, "$ cat z [? &&]"))
        self.assertTrue(has(self.p, "echo [? ||]"))
        self.assertTrue(has(self.p, "pwd [? case]"))
        self.assertTrue(has(self.p, "$ uptime [? case]"))

    def test_unreachable_after_exit(self):
        self.assertTrue(has(self.p, "$ whoami [UNREACHABLE] [? case]"))
        self.assertTrue(has(self.p, "$ hostname [UNREACHABLE]"))

    def test_trap_handler_is_a_conditional_call(self):
        self.assertTrue(has(self.p, "onerr [? trap EXIT]"))

    def test_command_text_and_comment(self):
        self.assertTrue(has(self.p, "$ make 2>&1") or has(self.p, "$ make"))
        self.assertTrue(has(self.p, "$ tail -n 5"))
        self.assertTrue(has(self.p, "$ uname -n"))
        self.assertNotIn("fake_call", self.p.stdout)

    def test_uncalled_function_flagged_with_its_calls(self):
        self.assertTrue(has(self.p, "unused [UNCALLED]"))

    def test_dotfile_is_bash(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".bash_profile")
            with open(path, "w", newline="\n") as fh:
                fh.write("export A=1\nif [ -n \"$B\" ]; then\n  ls\nfi\n")
            p = run("calltree", ["--no-color", "--no-loc", path])
        self.assertEqual(p.returncode, 0)
        self.assertIn("$ ls [? if]", p.stdout)


class PerlPhpTests(unittest.TestCase):
    def test_perl(self):
        p = calltree({"t.pl": '''sub a { print "a" }
sub unused { a() }
a();
a() if $x;
system("ls") unless $y;
my $o = `uname -a`;
open(F, "x") or die "no";
foreach my $i (1..3) { a(); }
exit 0;
a();
'''})
        self.assertTrue(has(p, "a [? if]"))
        self.assertTrue(has(p, "$ ls [system] [? unless]"))
        self.assertTrue(has(p, "$ uname -a [`]"))
        self.assertTrue(has(p, "die [? or]"))
        self.assertTrue(has(p, "a [? loop]"))
        self.assertTrue(has(p, "a [UNREACHABLE]"))
        self.assertIn("unused [UNCALLED]", p.stdout)

    def test_php(self):
        p = calltree({"t.php": '''<?php
class Repo {
    public function __construct() { $this->init(); }
    private function init() { error_log("init"); }
    public function fetch($u) { return shell_exec("curl -s " . $u); }
}
function helper($x) { return strtoupper($x); }
$r = new Repo();
$r->fetch("x");
echo helper("a");
if ($x) { system("ls"); }
$d = `date`;
if (false) { system("never"); }
exit(0);
helper("z");
'''})
        self.assertTrue(has(p, "Repo.__construct"))
        self.assertTrue(has(p, "Repo.init"))
        self.assertTrue(has(p, "error_log"))
        self.assertTrue(any("$ curl -s" in ln and "[shell_exec]" in ln for ln in lines(p)))
        self.assertTrue(has(p, "$ ls [system] [? if]"))
        self.assertTrue(has(p, "$ date [`]"))
        self.assertTrue(has(p, "$ never [system] [UNREACHABLE]"))
        self.assertTrue(has(p, "helper [UNREACHABLE]"))


class PowerShellTests(unittest.TestCase):
    SRC = '''function Write-Log { param($m) Write-Host $m }
function Invoke-Build {
    git status --short
    if (Test-Path .\\build) { Remove-Item .\\build } else { New-Item build }
    foreach ($f in Get-ChildItem) { & gcc -c $f.Name }
    try { Start-Process -FilePath notepad.exe } catch { Write-Log "failed" }
    return
    Write-Log "never"
}
function Unused { Get-Date }
Write-Log "start"
Invoke-Build
cmd /c dir
exit 0
Write-Log "after"
'''

    def setUp(self):
        self.p = calltree({"t.ps1": self.SRC})

    def test_functions_cmdlets_and_native_commands(self):
        self.assertTrue(has(self.p, "Write-Host"))             # cmdlet: library
        self.assertTrue(has(self.p, "$ git status --short"))   # native command: system
        self.assertTrue(has(self.p, "$ cmd /c dir"))
        self.assertTrue(has(self.p, "$ notepad.exe [Start-Process]"))

    def test_flags(self):
        self.assertTrue(has(self.p, "Remove-Item [? if]"))
        self.assertTrue(has(self.p, "New-Item [? else]"))
        self.assertTrue(has(self.p, "$ gcc -c $f.Name [? loop]"))
        self.assertTrue(has(self.p, "Write-Log [? catch]"))
        self.assertTrue(has(self.p, "Write-Log [UNREACHABLE]"))

    def test_uncalled_flagged(self):
        self.assertTrue(any("Unused" in ln and "[UNCALLED]" in ln for ln in lines(self.p)))


class ScriptFollowingTests(unittest.TestCase):
    FILES = {
        "top.sh": '''#!/bin/bash
log() { echo "$@"; }
get() {
  curl -s http://x
  helper.php a b
}
for h in a b; do
  get
done
log start
python3 tool.py --flag
ls -l
''',
        "helper.php": "<?php\nsystem('uname');\n",
        "tool.py": "import subprocess\nsubprocess.run(['./helper.php', 'z'])\n",
    }

    def test_follows_scripts_across_languages(self):
        p = calltree(self.FILES, only=["top.sh"])
        self.assertTrue(has(p, "get [? loop]"))
        self.assertTrue(has(p, "helper.php a b [php]"))
        self.assertTrue(has(p, "tool.py --flag [python]"))
        self.assertTrue(has(p, "$ uname [system]"))
        self.assertTrue(has(p, "helper.php z [php]"))

    def test_system_only_flattens_functions(self):
        p = calltree(self.FILES, ["-s"], only=["top.sh"])
        self.assertNotIn("log", p.stdout)
        self.assertNotIn("get", [ln.strip(" |`-") for ln in lines(p)])
        self.assertTrue(has(p, "$ curl -s http://x [? loop]"))
        self.assertTrue(has(p, "$ ls -l"))

    def test_scripts_only_and_only_cmd(self):
        p = calltree(self.FILES, ["-s", "--scripts-only"], only=["top.sh"])
        self.assertNotIn("curl", p.stdout)
        self.assertNotIn("ls -l", p.stdout)
        self.assertIn("helper.php", p.stdout)
        q = calltree(self.FILES, ["-s", "--only-cmd", "curl"], only=["top.sh"])
        self.assertIn("curl", q.stdout)
        self.assertNotIn("ls -l", q.stdout)

    def test_called_script_is_not_a_separate_root(self):
        p = calltree(self.FILES, only=["top.sh", "helper.php", "tool.py"])
        roots = [ln for ln in lines(p) if ln and ln[0] not in " |`"]
        self.assertEqual(roots, ["top.sh"])

    def test_cycle_between_scripts_terminates(self):
        p = calltree({"a.sh": "./b.sh\n", "b.sh": "./a.sh\n"}, only=["a.sh"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("(recursive)", p.stdout)


class NotFoundTests(unittest.TestCase):
    SH = '''#!/bin/bash
nowhere_cmd_xyz --flag
./here.sh
tool_in_path
$DYNAMIC
echo hi
sudo missing_cmd_qq
'''

    def run_it(self, extra=()):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as bindir:
            for name, text in (("t.sh", self.SH), ("here.sh", "#!/bin/bash\n:\n")):
                with open(os.path.join(d, name), "w", newline="\n") as fh:
                    fh.write(text)
                os.chmod(os.path.join(d, name), 0o755)
            for name in ("tool_in_path", "tool_in_path.bat"):
                with open(os.path.join(bindir, name), "w", newline="\n") as fh:
                    fh.write("#!/bin/sh\n:\n")
                os.chmod(os.path.join(bindir, name), 0o755)
            args = ["--no-color", "--no-loc", "--ascii", "-s"] + [
                a.replace("@BIN@", bindir) for a in extra] + [os.path.join(d, "t.sh")]
            return run("calltree", args)

    def test_missing_commands_are_flagged(self):
        p = self.run_it(["-P", "@BIN@"])
        self.assertTrue(has(p, "$ nowhere_cmd_xyz --flag [NOT FOUND]"))
        self.assertTrue(has(p, "$ sudo missing_cmd_qq [NOT FOUND]"))

    def test_found_in_path_in_script_dir_or_dynamic_not_flagged(self):
        p = self.run_it(["-P", "@BIN@"])
        self.assertTrue(has(p, "$ tool_in_path"))
        self.assertFalse(any("here.sh" in ln and "NOT FOUND" in ln for ln in lines(p)))
        self.assertFalse(any("DYNAMIC" in ln and "NOT FOUND" in ln for ln in lines(p)))

    def test_not_on_path_unless_told(self):
        self.assertTrue(has(self.run_it(), "$ tool_in_path [NOT FOUND]"))

    def test_no_check_disables(self):
        p = self.run_it(["--no-check"])
        self.assertNotIn("NOT FOUND", p.stdout)


class SwitchTests(unittest.TestCase):
    SRC = '''import os
def leaf():
    os.system("true")
    print("p")
def mid():
    leaf()
def top():
    mid()
top()
'''

    def test_max_depth(self):
        d0 = calltree({"t.py": self.SRC}, ["-d", "0"])
        self.assertEqual(lines(d0), ["t.py"])
        d1 = calltree({"t.py": self.SRC}, ["-d", "1"])
        self.assertTrue(has(d1, "top ..."))
        self.assertNotIn("mid", d1.stdout)
        full = calltree({"t.py": self.SRC})
        self.assertIn("leaf", full.stdout)

    def test_functions_only_and_system_only(self):
        f = calltree({"t.py": self.SRC}, ["-f"])
        self.assertNotIn("os.system", f.stdout)
        self.assertIn("print", f.stdout)
        s = calltree({"t.py": self.SRC}, ["-s"])
        self.assertIn("$ true", s.stdout)
        self.assertNotIn("print", s.stdout)
        self.assertNotIn("leaf", s.stdout)                     # functions are flattened away

    def test_no_lib(self):
        p = calltree({"t.py": self.SRC}, ["--no-lib"])
        self.assertNotIn("print", p.stdout)
        self.assertIn("leaf", p.stdout)

    def test_entry_function(self):
        p = calltree({"t.py": self.SRC}, ["-e", "mid"])
        self.assertEqual(lines(p)[0], "mid")
        self.assertIn("leaf", p.stdout)

    def test_unknown_entry_fails(self):
        p = calltree({"t.py": self.SRC}, ["-e", "nope"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("nope", p.stderr)

    def test_color_and_ascii(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.py")
            with open(path, "w") as fh:
                fh.write(self.SRC)
            c = run("calltree", ["--color", "always", path])
            self.assertIn("\x1b[1;32m", c.stdout)              # internal function: bold green
            self.assertIn("\x1b[1;31m", c.stdout)              # system call: bold red
            self.assertIn("\x1b[36m", c.stdout)                # library call: cyan
            a = run("calltree", ["--no-color", "--ascii", path])
            self.assertNotIn("\x1b[", a.stdout)
            self.assertIn("`-- ", a.stdout)
            self.assertTrue(all(ord(ch) < 128 for ch in a.stdout))

    def test_legend_and_usage_errors(self):
        self.assertIn("UNREACHABLE", run("calltree", ["--legend", "--no-color"]).stdout)
        self.assertEqual(run("calltree", []).returncode, 2)
        self.assertEqual(run("calltree", ["-d", "-1", "x"]).returncode, 2)

    def test_syntax_error_is_reported_not_fatal(self):
        p = calltree({"bad.py": "def (:\n", "ok.py": "print(1)\n"})
        self.assertIn("syntax error", p.stderr)
        self.assertIn("ok.py", p.stdout)


if __name__ == "__main__":
    unittest.main()
