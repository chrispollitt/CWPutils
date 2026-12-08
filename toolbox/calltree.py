#!/usr/bin/env python3
"""calltree - static call-tree viewer for bash, python, php, perl, PowerShell and C.

Prints, for each source file, the tree of calls made by its top-level code (or by main() / any
--entry function).  Every call is classified as

    internal  function defined in the scanned sources (followed / descended into)
    script    another scanned script run as a command, whatever its language (followed)
    library   anything else: builtins, imports, libc, cmdlets ...  (shown, never descended)
    system    system()/exec/backticks/popen and, in bash/PowerShell, external commands

and flagged when it only sometimes runs ([? if], [? loop], [? &&] ...) or can never run
([UNREACHABLE]: after exit/return/die, if (0), #if 0).  Functions nobody calls are not shown.

No external dependencies; needs Python 3.8+.  The analysis is static and heuristic (regex + brace
matching for everything except python, which uses the ast module); it never runs the code it reads.
"""
import argparse
import ast
import bisect
import itertools
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

FILL = '\x01'           # replaces the inside of string literals in masked text
NONNL = re.compile(r'[^\n]')
SELF_Q = {'self', 'this', 'cls', 'static', 'parent', 'super', 'SUPER'}


# ----------------------------------------------------------------- model --
@dataclass
class Call:
    name: str                       # bare callee name
    pos: int = 0                    # absolute offset (sort key)
    line: int = 0
    kind: str = 'call'              # call | sys | cmd (bash command word)
    qual: Optional[str] = None      # qualifier: self / module / Class / ?
    full: Optional[str] = None      # display name for library calls
    detail: str = ''                # command text (sys) / arguments (cmd)
    via: Optional[str] = None       # function used to run a sys command
    lib: bool = False               # known library: never resolve to user code
    ctor: bool = False              # `new Name`
    cond: tuple = ()                # why the call only sometimes runs: ('loop', 'if') ...
    dead: bool = False              # can never run (after exit/return, if (0) ...)


@dataclass(eq=False)
class Func:
    name: str
    file: str
    line: int
    lang: str
    cls: Optional[str] = None       # class / package
    module: Optional[str] = None    # file stem
    top: bool = False               # top-level code of a file
    stub: bool = False              # class without explicit constructor
    calls: list = field(default_factory=list)
    thunk: object = None

    @property
    def qname(self):
        if self.cls and not (self.lang == 'perl' and self.cls == 'main'):
            return '%s.%s' % (self.cls, self.name)
        return self.name

    @property
    def loc(self):
        return '%s:%d' % (os.path.basename(self.file), self.line)


class Lines:
    """offset -> 1-based line number"""
    def __init__(self, text):
        self.starts = [0] + [m.end() for m in re.finditer('\n', text)]

    def __call__(self, off):
        return bisect.bisect_right(self.starts, off)


class Program:
    def __init__(self):
        self.funcs = []
        self.by_name = {}
        self.classes = {}
        self.tops = []
        self.stems = set()
        self.stubs = {}
        self.search_dirs = []       # where to look for scripts that are run by name
        self.script_cache = {}
        self.paths = []

    def add(self, f, thunk=None):
        f.thunk = thunk
        self.funcs.append(f)
        if f.top:
            self.tops.append(f)
        else:
            self.by_name.setdefault(f.name.lower() if f.lang == 'powershell' else f.name,
                                    []).append(f)
        return f

    def finalize(self):
        for f in self.funcs:
            if f.thunk:
                f.calls = sorted(f.thunk(), key=lambda c: c.pos)
                f.thunk = None

    # -- resolution ------------------------------------------------------
    def ctor(self, cname):
        for n in ('__init__', '__construct'):
            for f in self.by_name.get(n, ()):
                if f.cls == cname:
                    return f
        info = self.classes.get(cname)
        if info:
            if cname not in self.stubs:
                self.stubs[cname] = Func(cname, info[0], info[1], 'class', stub=True)
            return self.stubs[cname]
        return None

    def resolve(self, call, cur):
        if call.lib:
            return None
        name = call.name.lower() if cur.lang == 'powershell' else call.name
        if call.ctor:
            return self.ctor(name)
        if call.qual is None and name in self.classes and cur.lang == 'python':
            return self.ctor(name)
        cands = self.by_name.get(name)
        if not cands:
            return None
        q = call.qual
        if q in ('SUPER', 'parent', 'super'):
            for f in cands:
                if f.cls and f.cls != cur.cls:
                    return f
            return None
        if q in SELF_Q:
            q = cur.cls
        if q and q != '?':
            for f in cands:
                if f.cls == q:
                    return f
            for f in cands:
                if f.cls is None and f.module == q:
                    return f
            # unknown qualifier: probably an object variable -> any method of that name
            for f in cands:
                if f.cls and f.lang == cur.lang:
                    return f
            return None
        if q == '?':
            for f in cands:
                if f.cls and f.lang == cur.lang:
                    return f
            return None
        if cur.lang == 'perl':
            # a bare sub name: same package first, then main, then any perl sub
            plain = [f for f in cands if f.lang == 'perl']
            for want in (cur.cls, 'main'):
                for f in plain:
                    if f.cls == want:
                        return f
        else:
            plain = [f for f in cands if f.cls is None and f.lang == cur.lang]
        if not plain:
            return None
        for f in plain:
            if f.file == cur.file:
                return f
        return plain[0]

    # -- scripts run as commands ------------------------------------------
    def script_for(self, name):
        """top-level Func of the script called `name` (loaded on demand from search_dirs)"""
        if name in self.script_cache:
            return self.script_cache[name]
        res = None
        for t in self.tops:
            if os.path.basename(t.file) == name:
                res = t
                break
        else:
            for d in self.search_dirs:
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    try:
                        lang = load_one(self, p)
                    except (SyntaxError, OSError):
                        lang = None
                    if lang:
                        self.finalize()
                        res = [t for t in self.tops if t.file == p][0]
                    break
        self.script_cache[name] = res
        return res

    def script_target(self, call):
        """(top Func, argument text) when the command text runs a scanned script"""
        text = '%s %s' % (call.name, call.detail) if call.kind == 'cmd' else call.detail
        toks = [t.strip('\'"').replace('\\', '/') for t in text.split()[:12]]
        if not toks:
            return None
        first = os.path.basename(toks[0])
        if first in ('source', '.'):                # bash: . file
            t = self.script_for(os.path.basename(toks[1])) if len(toks) > 1 else None
            return (t, '') if t is not None else None
        if first and first not in BASH_BUILTINS:
            t = self.script_for(first)
            if t is not None:
                return t, ' '.join(toks[1:])
        if first in WRAPPERS or first.startswith(('python', 'php', 'perl', 'ruby')):
            for j in range(1, len(toks)):
                tok = toks[j]
                b = os.path.basename(tok)
                if tok.startswith('-') or '=' in tok or tok.isdigit() or b in WRAPPERS \
                        or (len(tok) == 2 and tok[0] == '/'):
                    continue
                t = self.script_for(b)
                return (t, ' '.join(toks[j + 1:])) if t is not None else None
        return None

    def classify(self, call, cur):
        """-> (category, target): func | script | sys | lib"""
        if call.kind != 'sys':
            t = self.resolve(call, cur)
            if t is not None:
                return 'func', t
            if call.kind == 'cmd' and (ps_is_lib(call.name) if cur.lang == 'powershell'
                                       else call.name in BASH_BUILTINS):
                if call.name in ('source', '.'):
                    st = self.script_target(call)
                    if st:
                        return 'script', st
                return 'lib', None
            if call.kind != 'cmd':
                return 'lib', None
        st = self.script_target(call)
        if st:
            return 'script', st
        return 'sys', None


# --------------------------------------------------------- text helpers --
_BR = {}


def match_close(m, i, o='{', c='}'):
    """index of the bracket closing the one at m[i] (len-1 if unbalanced)"""
    pat = _BR.get((o, c))
    if pat is None:
        pat = _BR[(o, c)] = re.compile('[%s%s]' % (re.escape(o), re.escape(c)))
    d = 0
    for mm in pat.finditer(m, i):
        d += 1 if mm.group() == o else -1
        if d == 0:
            return mm.start()
    return len(m) - 1


def match_open(m, k):
    d = 0
    while k >= 0:
        if m[k] == ')':
            d += 1
        elif m[k] == '(':
            d -= 1
            if d == 0:
                return k
        k -= 1
    return 0


_ARGSEP = re.compile(r'[(\[{)\]},]')


def split_args(m, lo, hi):
    spans, d, s = [], 0, lo
    for mm in _ARGSEP.finditer(m, lo, hi):
        ch = mm.group()
        if ch in '([{':
            d += 1
        elif ch in ')]}':
            d -= 1
        elif d == 0:
            spans.append((s, mm.start()))
            s = mm.end()
    if m[s:hi].strip() or spans:
        spans.append((s, hi))
    return spans


def stmt_end(m, i, stops=';'):
    d, n = 0, len(m)
    while i < n:
        c = m[i]
        if c in '([{':
            d += 1
        elif c in ')]}':
            d -= 1
            if d < 0:
                return i
        elif c in stops and d == 0:
            return i
        i += 1
    return n


def region(m, lo, hi, excl):
    """m[lo:hi] with every `excl` range blanked (newlines kept)"""
    parts, p = [], lo
    for a, b in sorted(excl):
        a, b = max(a, p), min(b, hi)
        if a >= b:
            continue
        parts.append(m[p:a])
        parts.append(NONNL.sub(' ', m[a:b]))
        p = b
    parts.append(m[p:hi])
    return ''.join(parts)


def literal(raw):
    """content of a leading '...' / "..." literal, else None"""
    raw = raw.strip()
    if raw[:1] in ('"', "'"):
        q, j = raw[0], 1
        while j < len(raw) and raw[j] != q:
            j += 2 if raw[j] == '\\' else 1
        return raw[1:j]
    return None


def collapse(s):
    return ' '.join(s.split())


def arg_text(raw):
    lit = literal(raw)
    if lit is None:
        return '<%s>' % collapse(raw)
    raw = raw.strip()
    rest = raw[len(lit) + 2:].strip()
    if rest and rest[0] in '.+' and len(raw) > len(lit) + 2:    # "cmd " . $x  -> keep marker
        lit += ' ...'
    return lit


def fill_range(out, a, b, ch=FILL):
    for k in range(a, min(b, len(out))):
        if out[k] != '\n':
            out[k] = ch


# ------------------------------------------------------------------ python --
PY_SYS = re.compile(
    r'^(os\.(system|popen\w*|exec\w+|spawn\w+|posix_spawnp?)'
    r'|subprocess\.(run|call|check_call|check_output|Popen|getoutput|getstatusoutput)'
    r'|commands\.\w+|pty\.spawn|asyncio\.create_subprocess_(exec|shell))$')


def _dotted(n):
    if isinstance(n, ast.Name):
        return [n.id]
    if isinstance(n, ast.Attribute):
        d = _dotted(n.value)
        return d + [n.attr] if d is not None else None
    return None


def _unparse(n):
    try:
        return ast.unparse(n)
    except Exception:
        return '?'


def _py_cmd(n):
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    if isinstance(n, (ast.List, ast.Tuple)):
        return ' '.join(e.value if isinstance(e, ast.Constant) and isinstance(e.value, str)
                        else '<%s>' % _unparse(e) for e in n.elts)
    return '<%s>' % _unparse(n)


def _py_call(n, imports, prog):
    parts = _dotted(n.func)
    if parts is None:
        if not isinstance(n.func, ast.Attribute):
            return None
        parts, qual, name = None, '?', n.func.attr
        full = '?.' + name
    else:
        name = parts[-1]
        qual = parts[0] if len(parts) > 1 else None
        root = parts[0]
        real = '.'.join([imports.get(root, root)] + parts[1:])
        full = real
    c = Call(name, pos=n.lineno * 10000 + n.col_offset, line=n.lineno, qual=qual, full=full)
    if parts is not None:
        root = parts[0]
        if root in imports:
            imp = imports[root]
            if not imp.startswith('.') and imp.split('.')[0] not in prog.stems:
                c.lib = True
            if PY_SYS.match(full):
                arg = n.args[1 if full.startswith('os.spawn') and len(n.args) > 1 else 0] \
                    if n.args else None
                if arg is None:
                    for k in n.keywords:
                        if k.arg == 'args':
                            arg = k.value
                c.kind, c.via = 'sys', full
                c.detail = _py_cmd(arg) if arg is not None else '?'
    return c


_PY_EXIT = {'sys.exit', 'exit', 'quit', 'os._exit', 'os.abort'}


def _py_const(n):
    """True / False when a condition is a constant, else None"""
    if isinstance(n, ast.Constant) and (n.value is None or isinstance(n.value, (bool, int, float))):
        return bool(n.value)
    return None


def _py_main_guard(t):
    return (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == '__name__'
            and len(t.comparators) == 1 and isinstance(t.comparators[0], ast.Constant)
            and t.comparators[0].value == '__main__')


def _py_exits(lst):
    return any(_py_terminal(x) for x in lst)


def _py_terminal(s):
    """does this statement always leave the enclosing block?"""
    if isinstance(s, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
        return True
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call):
        p = _dotted(s.value.func)
        return p is not None and '.'.join(p) in _PY_EXIT
    if isinstance(s, ast.If):
        return bool(s.orelse) and _py_exits(s.body) and _py_exits(s.orelse)
    if isinstance(s, (ast.With, ast.AsyncWith)):
        return _py_exits(s.body)
    return False


_PY_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_PY_COMP = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)


def _py_collect(body, imports, prog):
    """calls made by a statement list, each tagged with its conditions / reachability"""
    calls = []

    def expr(n, cond, dead):
        if isinstance(n, _PY_DEFS):
            return
        if isinstance(n, ast.Call):
            c = _py_call(n, imports, prog)
            if c:
                c.cond, c.dead = tuple(cond), dead
                calls.append(c)
            for ch in ast.iter_child_nodes(n):
                expr(ch, cond, dead)
        elif isinstance(n, ast.BoolOp):
            op = '&&' if isinstance(n.op, ast.And) else '||'
            expr(n.values[0], cond, dead)
            for v in n.values[1:]:
                expr(v, cond + [op], dead)
        elif isinstance(n, ast.IfExp):
            expr(n.test, cond, dead)
            expr(n.body, cond + ['?:'], dead)
            expr(n.orelse, cond + ['?:'], dead)
        elif isinstance(n, _PY_COMP):
            gens, inner = n.generators, cond + ['loop']
            expr(gens[0].iter, cond, dead)
            for i, g in enumerate(gens):
                if i:
                    expr(g.iter, inner, dead)
                for t in g.ifs:
                    expr(t, inner, dead)
            for e in ((n.key, n.value) if isinstance(n, ast.DictComp) else (n.elt,)):
                expr(e, inner, dead)
        elif isinstance(n, ast.Lambda):
            expr(n.body, cond + ['lambda'], dead)
        else:
            for ch in ast.iter_child_nodes(n):
                expr(ch, cond, dead)

    def block(lst, cond, dead):
        for s in lst:
            stmt(s, cond, dead)
            if _py_terminal(s):
                dead = True

    def stmt(s, cond, dead):
        if isinstance(s, _PY_DEFS):
            return
        if isinstance(s, ast.If):
            expr(s.test, cond, dead)
            k = _py_const(s.test)
            guard = _py_main_guard(s.test)
            block(s.body, cond if guard else cond + ['if'], dead or k is False)
            block(s.orelse, cond + ['else'], dead or k is True)
        elif isinstance(s, ast.While):
            expr(s.test, cond, dead)
            block(s.body, cond + ['loop'], dead or _py_const(s.test) is False)
            block(s.orelse, cond + ['loop'], dead)
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            expr(s.iter, cond, dead)
            block(s.body, cond + ['loop'], dead)
            block(s.orelse, cond + ['loop'], dead)
        elif isinstance(s, ast.Try) or s.__class__.__name__ == 'TryStar':
            block(s.body, cond, dead)
            for h in s.handlers:
                if h.type:
                    expr(h.type, cond, dead)
                block(h.body, cond + ['except'], dead)
            block(s.orelse, cond + ['else'], dead)
            block(s.finalbody, cond, dead)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for it in s.items:
                expr(it.context_expr, cond, dead)
            block(s.body, cond, dead)
        elif s.__class__.__name__ == 'Match':
            expr(s.subject, cond, dead)
            for case in s.cases:
                block(case.body, cond + ['case'], dead)
        else:
            for ch in ast.iter_child_nodes(s):
                expr(ch, cond, dead)

    block(body, [], False)
    calls.sort(key=lambda c: c.pos)
    return calls


def extract_python(prog, path, text):
    tree = ast.parse(text, filename=path)
    stem = module_stem(path)
    imports = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imports[a.asname or a.name.split('.')[0]] = a.name if a.asname else a.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom):
            mod = '.' * node.level + (node.module or '')
            for a in node.names:
                imports[a.asname or a.name] = mod + '.' + a.name if mod.strip('.') else mod + a.name

    top = Func(os.path.basename(path), path, 1, 'python', module=stem, top=True)
    top.calls = _py_collect(tree.body, imports, prog)
    prog.add(top)

    def find(node, cls):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f = Func(ch.name, path, ch.lineno, 'python', cls=cls, module=stem)
                f.calls = _py_collect(ch.body, imports, prog)
                prog.add(f)
                find(ch, None)
            elif isinstance(ch, ast.ClassDef):
                prog.classes[ch.name] = (path, ch.lineno)
                find(ch, ch.name)
            else:
                find(ch, cls)
    find(tree, None)


# ------------------------------------------------- control flow (C, PHP, Perl) --
# Works on masked text (no strings / comments).  flow() finds regions that only run
# sometimes (conds: (start, end, reason)) and regions that can never run (deads).
_CTL = re.compile(r'(?<![\w$@%&>:])(if|elseif|elsif|else|unless|while|until|for|foreach|switch'
                  r'|catch|do|case|default)\b(?!\s*=>)')
_TERM = re.compile(r'(?:(?<=;)|(?<=\{)|(?<=\})|(?<![\s\S]))\s*'
                   r'(return|exit|die|abort|_exit|throw|goto|break|continue|last|next|redo)\b(?!\s*=>)')
_DEAD_STOP = re.compile(r'[{}]|(?<![\w$])(?:case\b|default\s*:)'
                        r'|(?:(?<=;)|(?<=\{)|(?<=\}))\s*[A-Za-z_]\w*\s*:(?!:)')
_MODS = {'if': 'if', 'unless': 'unless', 'while': 'loop', 'until': 'loop', 'for': 'loop',
         'foreach': 'loop'}
_SC_C = re.compile(r'&&|\|\||\?')
_SC_PHP = re.compile(r'&&|\|\||\?\?|\?(?![>\-])|\band\b|\bor\b', re.I)
_SC_PERL = re.compile(r'&&|\|\||\?|\band\b|\bor\b')
_SC_NAME = {'&&': '&&', '||': '||', '?': '?:', '??': '??', 'and': 'and', 'or': 'or'}
_FALSE = {'0', 'false', 'FALSE', 'False', 'NULL', 'null', '$false', '$FALSE', '$False', '$null'}
# PowerShell: keywords are case-insensitive and `ForEach-Object` must not look like `foreach`
_CTL_PS = re.compile(r'(?<![\w$@%&>:.-])(if|elseif|else|while|until|for|foreach|switch|catch|do|trap)'
                     r'\b(?![-\w])', re.I)
_TERM_PS = re.compile(r'(?:(?<=[;{}\n])|(?<![\s\S]))[ \t]*(return|exit|throw|break|continue)\b(?![-\w])', re.I)
_SC_PS = re.compile(r'&&|\|\||(?<![\w-])-and\b|(?<![\w-])-or\b', re.I)
_PS_PIPE_BLOCK = re.compile(r'\|[ \t]*(foreach-object|foreach|%|where-object|where|\?)[ \t]*\{', re.I)


def _ws(seg, i):
    n = len(seg)
    while i < n and seg[i].isspace():
        i += 1
    return i


def _stmt_extent(seg, i, rx=None):
    """end offset of the statement (or block) that starts at i"""
    rx = rx or _CTL
    n = len(seg)
    i = _ws(seg, i)
    if i >= n:
        return n
    if seg[i] == '{':
        return match_close(seg, i) + 1
    m = rx.match(seg, i)
    if m and m.group(1).lower() not in ('case', 'default'):
        kw, j = m.group(1).lower(), m.end()
        if kw in ('else', 'do'):
            e = _stmt_extent(seg, j, rx)
            if kw == 'do':
                k = _ws(seg, e)
                if seg[k:k + 5].lower().startswith(('while', 'until')):
                    e = stmt_end(seg, k) + 1
            return min(e, n)
        j = _ws(seg, j)
        if j < n and seg[j] == '(':
            j = match_close(seg, j, '(', ')') + 1
        e = _stmt_extent(seg, j, rx)
        while kw in ('if', 'elseif', 'elsif', 'unless'):
            mm = rx.match(seg, _ws(seg, e))
            if not (mm and mm.group(1).lower() in ('else', 'elseif', 'elsif')):
                break
            e = _stmt_extent(seg, mm.start(), rx)
        return min(e, n)
    return min(stmt_end(seg, i) + 1, n)


def _stmt_start(seg, p):
    d, k = 0, p - 1
    while k >= 0:
        c = seg[k]
        if c in ')]':
            d += 1
        elif c in '([':
            d -= 1
        elif c == '}' and d == 0 or c in ';{' and d <= 0:
            return k + 1
        k -= 1
    return 0


def _case_end(seg, i):
    d = 0
    for m in re.finditer(r'[{}]|(?<![\w$])(?:case\b|default\s*:)', seg[i:]):
        t = m.group()
        if t == '{':
            d += 1
        elif t == '}':
            if d == 0:
                return i + m.start()
            d -= 1
        elif d == 0:
            return i + m.start()
    return len(seg)


def _dead_end(seg, i):
    d = 0
    for m in _DEAD_STOP.finditer(seg, i):
        t = m.group()
        if t == '{':
            d += 1
        elif t == '}':
            if d == 0:
                return m.start()
            d -= 1
        elif d == 0:
            return m.start()
    return len(seg)


def _operand_end(seg, i, stop_comma, nl=False):
    d, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c in '([{':
            d += 1
        elif c in ')]}':
            d -= 1
            if d < 0:
                return i
        elif d == 0 and (c == ';' or (stop_comma and c == ',') or (nl and c == chr(10))):
            return i
        i += 1
    return n


def flow(seg, lang):
    conds, deads, n, elif_pos = [], [], len(seg), set()
    ps = lang == 'powershell'
    rx = _CTL_PS if ps else _CTL
    for m in rx.finditer(seg):
        kw, p, e = m.group(1).lower(), m.start(1), m.end(1)
        if kw in ('case', 'default'):
            if lang in ('perl', 'powershell'):
                continue
            k, d = e, 0
            while k < n:
                ch = seg[k]
                if ch in '([':
                    d += 1
                elif ch in ')]':
                    d -= 1
                elif ch == ':' and d == 0:
                    if seg[k + 1:k + 2] == ':':
                        k += 2
                        continue
                    break
                elif ch in ';{}':
                    k = n
                    break
                k += 1
            if k >= n or (kw == 'default' and seg[e:k].strip()):
                continue
            conds.append((k + 1, _case_end(seg, k + 1), 'case'))
            continue
        if kw in ('do', 'trap'):
            continue
        q = p - 1
        while q >= 0 and seg[q].isspace():
            q -= 1
        at_start = q < 0 or seg[q] in ';{}'
        if lang == 'perl' and not at_start and kw in _MODS:         # statement modifier
            conds.append((_stmt_start(seg, p), p, _MODS[kw]))
            continue
        if kw == 'else':
            k = _ws(seg, e)
            mm = rx.match(seg, k)
            if mm and mm.group(1).lower() == 'if':
                elif_pos.add(k)
            else:
                conds.append((e, _stmt_extent(seg, e, rx), 'else'))
            continue
        if kw == 'switch' and ps:                    # every { block } directly inside is a case
            j = _ws(seg, e)
            if j < n and seg[j] == '(':
                j = _ws(seg, match_close(seg, j, '(', ')') + 1)
            elif seg[j:j + 1] == '-':                # switch -Regex ($x) { ... }
                pm = re.compile(r'[^({;\n]*\(').match(seg, j)
                j = _ws(seg, match_close(seg, pm.end() - 1, '(', ')') + 1) if pm else n
            if j < n and seg[j] == '{':
                end, k = match_close(seg, j), j + 1
                while k < end:
                    if seg[k] == '{':
                        ce = match_close(seg, k)
                        conds.append((k, ce + 1, 'case'))
                        k = ce
                    k += 1
            continue
        if kw == 'switch':
            continue
        j = _ws(seg, e)
        cexpr, hdr = '', j
        if j < n and seg[j] == '(':
            ce = match_close(seg, j, '(', ')')
            cexpr, hdr = seg[j + 1:ce].strip(), ce + 1
        elif ps and kw == 'catch':                  # catch [Type] { ... }
            hdr = seg.find('{', j)
            if hdr < 0:
                continue
        elif lang == 'perl' and kw in ('for', 'foreach'):
            pm = re.compile(r'[^({;]*\(').match(seg, j)
            if not pm:
                continue
            hdr = match_close(seg, pm.end() - 1, '(', ')') + 1
        else:
            continue
        be = _stmt_extent(seg, hdr, rx)
        if kw in ('elseif', 'elsif') or p in elif_pos:
            conds.append((p, be, 'elif'))
        elif kw in ('while', 'until', 'for', 'foreach'):
            if cexpr in _FALSE and kw == 'while':
                deads.append((hdr, be))
            else:
                conds.append((hdr, be, 'loop'))
        elif kw == 'catch':
            conds.append((hdr, be, 'catch'))
        elif cexpr in _FALSE and kw == 'if':
            deads.append((hdr, be))
        else:
            conds.append((hdr, be, kw))
    for m in (_TERM_PS if ps else _TERM).finditer(seg):               # code after exit / return
        p = m.start(1)
        if ps:
            nl = re.compile(r'[;\n}]').search(seg, p)
            e = nl.start() if nl else n
        else:
            e = stmt_end(seg, p)
        if lang == 'perl' and re.search(r'\b(if|unless|while|until|for|foreach)\b', seg[p:e]):
            continue
        if e + 1 < n:
            deads.append((e + 1, _dead_end(seg, e + 1)))
    if ps:                                                            # | ForEach-Object { }
        for m in _PS_PIPE_BLOCK.finditer(seg):
            o = m.end() - 1
            conds.append((o, match_close(seg, o) + 1,
                          'loop' if m.group(1).lower() in ('foreach-object', 'foreach', '%') else 'filter'))
    pat = {'c': _SC_C, 'php': _SC_PHP, 'powershell': _SC_PS}.get(lang, _SC_PERL)   # && || ?: and or
    for m in pat.finditer(seg):
        op = m.group().lower().lstrip('-')
        if op == '?' and seg[m.end():m.end() + 1] == ':' and lang == 'php':
            pass
        conds.append((m.end(), _operand_end(seg, m.end(), op not in ('and', 'or'), ps), _SC_NAME[op]))
    return conds, deads


def annotate(items, seg, lang, conds=(), deads=()):
    """items: [(offset in seg, Call)] -> set Call.cond / Call.dead"""
    cs, ds = flow(seg, lang)
    cs = sorted(cs + list(conds))
    ds = ds + list(deads)
    for rel, c in items:
        reasons = []
        for a, b, r in cs:
            if a <= rel < b and (not reasons or reasons[-1] != r):
                reasons.append(r)
        c.cond = tuple(reasons)
        c.dead = any(a <= rel < b for a, b in ds)


def c_preproc(text):
    """conditional compilation ranges: (start, end, reason); reason None = never compiled"""
    out, stack = [], []
    for m in re.finditer(r'(?m)^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b([^\n]*)', text):
        d, arg, a = m.group(1), m.group(2).strip(), m.end()
        if d != 'if' and d != 'ifdef' and d != 'ifndef':
            if not stack:
                continue
            s0, r0, dead0 = stack.pop()
            out.append((s0, m.start(), r0))
        if d in ('if', 'ifdef', 'ifndef'):
            r = None if (d == 'if' and arg == '0') else \
                '' if (d == 'if' and arg == '1') else ('#%s %s' % (d, arg))[:28]
            stack.append((a, r, r is None))
        elif d in ('elif', 'else'):
            if dead0 and d == 'else':
                r = ''                                  # `#if 0 ... #else` : the else part is live
            elif d == 'else':
                r = '#else' if r0 != '' else None       # `#if 1 ... #else` : never compiled
            else:
                r = ('#elif %s' % arg)[:28]
            stack.append((a, r, r is None))
    return out


# ----------------------------------------------------------------------- C --
C_NOCALL = set('''if else for while do switch case return sizeof defined typeof __typeof__
alignof _Alignof __attribute__ _Static_assert static_assert offsetof asm __asm__ __asm _Generic
__declspec __extension__ void int char long short float double unsigned signed struct union enum
const volatile static register extern typedef inline'''.split())
C_SYS = {'system', 'popen', 'execl', 'execlp', 'execle', 'execv', 'execvp', 'execvpe', 'execve',
         'fexecve', 'posix_spawn', 'posix_spawnp'}
_C_CALL = re.compile(r'([A-Za-z_]\w*)\s*\(')
_C_EXTERN = re.compile(r'extern\s*"\x01*"\s*$')


def mask_c(src):
    n, out, i = len(src), list(src), 0
    while i < n:
        c = src[i]
        if c == '/' and src.startswith('//', i):
            j = src.find('\n', i)
            j = n if j < 0 else j
            fill_range(out, i, j, ' ')
            i = j
        elif c == '/' and src.startswith('/*', i):
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
            fill_range(out, i, j, ' ')
            i = j
        elif c in '"\'':
            j = i + 1
            while j < n and src[j] != c and src[j] != '\n':
                j += 2 if src[j] == '\\' else 1
            fill_range(out, i + 1, j)
            i = j + 1
        elif c == '#' and not src[src.rfind('\n', 0, i) + 1:i].strip():
            j = i
            while j < n:
                e = src.find('\n', j)
                e = n if e < 0 else e
                if src[j:e].rstrip().endswith('\\') and e < n:
                    j = e + 1
                    continue
                j = e
                break
            fill_range(out, i, j, ' ')
            i = j
        else:
            i += 1
    return ''.join(out)


def c_functions(m):
    res, i = [], 0
    while True:
        i = m.find('{', i)
        if i < 0:
            break
        close = match_close(m, i)
        k = i - 1
        while k >= 0 and m[k].isspace():
            k -= 1
        if k >= 0 and m[k] == ')':
            p = match_open(m, k)
            lo = max(0, p - 200)
            mm = re.search(r'([A-Za-z_]\w*)\s*$', m[lo:p])
            if mm and mm.group(1) not in C_NOCALL:
                res.append((mm.group(1), lo + mm.start(1), i, close))
        elif _C_EXTERN.search(m[max(0, i - 40):i]):
            i += 1
            continue
        i = close + 1
    return res


def _c_sys_detail(orig, m, name, o, c):
    args = split_args(m, o + 1, c)
    raw = [orig[a:b] for a, b in args]
    if not raw:
        return '?'
    lits = [literal(r) for r in raw]
    if name in ('execl', 'execlp', 'execle'):
        parts = [lits[0] if lits[0] is not None else '<%s>' % collapse(raw[0])]
        for r, lit in zip(raw[2:], lits[2:]):
            if lit is None:
                break
            parts.append(lit)
        return ' '.join(parts)
    idx = 1 if name.startswith('posix_spawn') and len(raw) > 1 else 0
    return arg_text(raw[idx])


def c_calls(orig, m, lo, hi, lines, ppc=()):
    calls = []
    for mm in _C_CALL.finditer(m, lo, hi):
        name, s = mm.group(1), mm.start(1)
        if name in C_NOCALL:
            continue
        chunk = m[max(0, s - 60):s].rstrip()
        if chunk.endswith('.') or chunk.endswith('->'):
            q = re.search(r'([A-Za-z_]\w*)\s*(?:\.|->)$', chunk)
            full = '%s%s%s' % (q.group(1) if q else '?', '->', name)
            calls.append(Call(name, s, lines(s), qual='?', full=full, lib=True))
            continue
        if name in C_SYS:
            o = mm.end() - 1
            c = match_close(m, o, '(', ')')
            calls.append(Call(name, s, lines(s), kind='sys', via=name,
                              detail=_c_sys_detail(orig, m, name, o, c)))
            continue
        calls.append(Call(name, s, lines(s)))
    conds = [(a - lo, b - lo, r) for a, b, r in ppc if r]
    deads = [(a - lo, b - lo) for a, b, r in ppc if r is None]
    annotate([(c.pos - lo, c) for c in calls], m[lo:hi], 'c', conds, deads)
    return calls


def extract_c(prog, path, text):
    m, lines, stem = mask_c(text), Lines(text), module_stem(path)
    ppc = c_preproc(text)
    for name, npos, lo, hi in c_functions(m):
        f = Func(name, path, lines(npos), 'c', module=stem)
        f.calls = c_calls(text, m, lo + 1, hi, lines, ppc)
        prog.add(f)


# -------------------------------------------------------------------- PHP --
PHP_KW = set('''if while for foreach switch catch elseif else array list isset empty unset echo print
return exit die include require include_once require_once and or xor use fn function declare
match self static parent eval new class'''.split())
PHP_SYS = {'system', 'exec', 'shell_exec', 'passthru', 'popen', 'proc_open', 'pcntl_exec'}
_PHP_OPEN = re.compile(r'<\?(?:php\b|=)', re.I)
_PHP_HEREDOC = re.compile(r'<<<[ \t]*(["\']?)([A-Za-z_]\w*)\1[ \t]*\n')
_PHP_CLOSE = re.compile(r'\n|\?>')
_PHP_FUNC = re.compile(r'\bfunction\s*&?\s*([A-Za-z_]\w*)\s*\(')
_PHP_CLASS = re.compile(
    r'(?<![:\w$>])(?:class|trait|interface|enum)\s+([A-Za-z_]\w*)[^{;]*\{')
_PHP_METH = re.compile(r'(\$?[A-Za-z_\\][\w\\]*|[)\]])\s*(?:->|\?->|::)\s*([A-Za-z_]\w*)\s*\(')
_PHP_NEW = re.compile(r'\bnew\s+\\?((?:[A-Za-z_]\w*\\)*[A-Za-z_]\w*)')
_PHP_PLAIN = re.compile(r'(?<![\w$>:\\])\\?(?:[A-Za-z_]\w*\\)*([A-Za-z_]\w*)\s*\(')
_PHP_DEFPRE = re.compile(r'(?:\bfunction|\bnew)\s*&?\s*$')


def mask_php(src):
    n, out, specials, i, inphp = len(src), list(src), [], 0, False
    while i < n:
        if not inphp:
            m = _PHP_OPEN.search(src, i)
            j = m.end() if m else n
            fill_range(out, i, j, ' ')
            i, inphp = j, bool(m)
            continue
        c = src[i]
        if c == '?' and src.startswith('?>', i):
            fill_range(out, i, i + 2, ' ')
            i, inphp = i + 2, False
        elif (c == '#' and not src.startswith('#[', i)) or src.startswith('//', i):
            m = _PHP_CLOSE.search(src, i)
            j = m.start() if m else n
            fill_range(out, i, j, ' ')
            i = j
        elif src.startswith('/*', i):
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
            fill_range(out, i, j, ' ')
            i = j
        elif c in '\'"`':
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == '\\' else 1
            j = min(j, n)
            if c == '`':
                specials.append((i, src[i + 1:j]))
            fill_range(out, i + 1, j)
            i = j + 1
        elif src.startswith('<<<', i) and _PHP_HEREDOC.match(src, i):
            m = _PHP_HEREDOC.match(src, i)
            e = re.compile(r'(?m)^[ \t]*' + re.escape(m.group(2)) + r'\b').search(src, m.end())
            j = e.start() if e else n
            fill_range(out, m.end(), j)
            i = e.end() if e else n
        else:
            i += 1
    return ''.join(out), specials


def extract_php(prog, path, text):
    m, specials = mask_php(text)
    lines, stem = Lines(text), module_stem(path)
    classes = []
    for cm in _PHP_CLASS.finditer(m):
        o = cm.end() - 1
        classes.append((o, match_close(m, o), cm.group(1)))
        prog.classes[cm.group(1)] = (path, lines(cm.start(1)))
    funcs = []
    for fm in _PHP_FUNC.finditer(m):
        p = match_close(m, fm.end() - 1, '(', ')')
        k = p + 1
        while k < len(m) and m[k] not in '{;':
            k += 1
        if k >= len(m) or m[k] == ';':
            continue                      # abstract / interface method
        funcs.append((fm.group(1), fm.start(1), k, match_close(m, k)))
    excl = [(o, c + 1) for _, _, o, c in funcs]

    def calls_in(lo, hi, ex):
        seg = region(m, lo, hi, ex)
        found = {}

        def add(s, name, qual, full, **kw):
            if s not in found and name.lower() not in PHP_KW:
                found[s] = (name, qual, full, kw)
        for mm in _PHP_NEW.finditer(seg):
            nm = mm.group(1).split('\\')[-1]
            if nm.lower() not in ('static', 'self', 'parent', 'class'):
                found[mm.start()] = (nm, None, 'new ' + nm, {'ctor': True})
        for mm in _PHP_METH.finditer(seg):
            q = mm.group(1)
            qual = '?' if q in (')', ']') else q.lstrip('$\\').split('\\')[-1]
            add(mm.start(2), mm.group(2), qual, '%s->%s' % (q, mm.group(2)))
        for mm in _PHP_PLAIN.finditer(seg):
            s = mm.start(1)
            if _PHP_DEFPRE.search(seg[max(0, s - 24):s]):
                continue
            add(s, mm.group(1), None, mm.group(1))
        out = []
        for s in sorted(found):
            name, qual, full, kw = found[s]
            ap = lo + s
            c = Call(name, ap, lines(ap), qual=qual, full=full, **kw)
            if qual is None and not kw and name in PHP_SYS:
                o = seg.find('(', s)
                cl = match_close(seg, o, '(', ')')
                args = split_args(seg, o + 1, cl)
                c.kind, c.via = 'sys', name
                c.detail = arg_text(text[lo + args[0][0]:lo + args[0][1]]) if args else '?'
            out.append(c)
        for pos, cmd in specials:
            if lo <= pos < hi and not any(a <= pos < b for a, b in ex):
                out.append(Call('`', pos, lines(pos), kind='sys', via='`', detail=cmd))
        annotate([(c.pos - lo, c) for c in out], seg, 'php')
        return out

    for name, npos, o, c in funcs:
        cls = None
        for co, cc, cn in classes:
            if co < o < cc:
                cls = cn
        f = Func(name, path, lines(npos), 'php', cls=cls, module=stem)
        inner = [(a, b) for a, b in excl if o < a and b <= c]
        f.calls = calls_in(o + 1, c, inner)
        prog.add(f)
    top = Func(os.path.basename(path), path, 1, 'php', module=stem, top=True)
    top.calls = calls_in(0, len(m), excl)
    prog.add(top)


# -------------------------------------------------------------------- Perl --
PERL_KW = set('''if elsif else unless while until for foreach and or not xor x lt gt le ge eq ne cmp
return my our local state sub use no package do eval q qq qw qr m s tr y defined exists delete
scalar wantarray ref last next redo goto BEGIN END __PACKAGE__ __FILE__ __LINE__'''.split())
PERL_BUILTINS = set('''print printf say push pop shift unshift splice join split map grep sort reverse
keys values each die warn open close binmode eof read readline chomp chop chdir mkdir rmdir unlink
rename opendir readdir closedir sprintf lc uc lcfirst ucfirst length substr index rindex sleep time
localtime gmtime exit require rand srand int abs sqrt pack unpack sysopen seek tell select
wait waitpid kill fork exec system'''.split())
_QUOTE_OPS = {'q', 'qq', 'qw', 'qr', 'qx', 'm', 's', 'tr', 'y'}
_BRACKETS = {'(': ')', '[': ']', '{': '}', '<': '>'}
_REGEX_WORDS = set('''split grep map join if unless and or not return push unshift x lt gt le ge eq
ne cmp while until print say warn die when'''.split())
_PERL_HEREDOC = re.compile(r'<<(~?)(?:\s*"([^"\n]+)"|\s*\'([^\'\n]+)\'|([A-Za-z_]\w*))')
_PERL_CUT = re.compile(r'(?m)^=cut\b.*$')
_WORD = re.compile(r'\w+')
_PERL_SUB = re.compile(
    r"\bsub\s+([A-Za-z_][\w:']*)\s*(?:\([^)]*\))?\s*(?::\s*\w+(?:\([^)]*\))?\s*)*\{")
_PERL_PKG = re.compile(r'\bpackage\s+([\w:]+)\s*[;{]')
_P_METH = re.compile(r'(\$?[A-Za-z_][\w:]*|[)\]}])\s*->\s*([A-Za-z_][\w:]*)')
_P_AMP = re.compile(r'(?<![&\w$)\]}])&\s*([A-Za-z_][\w:]*)')
_P_FUNC = re.compile(r'(?<![\w$@%&>:\\])([A-Za-z_]\w*(?:::\w+)*)\s*\(')
_P_SUBPRE = re.compile(r'\bsub\s+$')


def mask_perl(src):
    n, out, specials, pending, i = len(src), list(src), [], [], 0

    def read_delim(i, d):
        close = _BRACKETS.get(d, d)
        j, depth = i + 1, 1
        while j < n:
            ch = src[j]
            if ch == '\\':
                j += 2
                continue
            if close != d and ch == d:
                depth += 1
            elif ch == close:
                depth -= 1
                if depth == 0:
                    return i + 1, j, j + 1
            j += 1
        return i + 1, n, n

    def regex_start(i):
        k = i - 1
        while k >= 0 and out[k] in ' \t\n':
            k -= 1
        if k < 0:
            return True
        ch = out[k]
        if ch in '(,=~!&|{;:?<>+*%^-':
            return True
        if ch.isalnum() or ch == '_':
            e = k
            while k >= 0 and (out[k].isalnum() or out[k] == '_'):
                k -= 1
            if k >= 0 and out[k] in '$@%&':
                return False
            return ''.join(out[k + 1:e + 1]) in _REGEX_WORDS
        return False

    while i < n:
        c = src[i]
        prev = src[i - 1] if i else ''
        if c == '\n':
            i += 1
            for tag, indent in pending:
                while i < n:
                    j = src.find('\n', i)
                    j = n if j < 0 else j
                    line = src[i:j]
                    done = (line.strip() if indent else line) == tag
                    fill_range(out, i, j, ' ' if done else FILL)
                    i = j + 1
                    if done:
                        break
            pending = []
        elif c == '#':
            if prev == '$':
                i += 1
                continue
            j = src.find('\n', i)
            j = n if j < 0 else j
            fill_range(out, i, j, ' ')
            i = j
        elif c == '=' and (i == 0 or prev == '\n') and i + 1 < n and src[i + 1].isalpha():
            m = _PERL_CUT.search(src, i)
            j = m.end() if m else n
            fill_range(out, i, j, ' ')
            i = j
        elif c in '\'"`':
            if prev == '$':
                i += 1
                continue
            a, b, nx = read_delim(i, c)
            if c == '`':
                specials.append((i, src[a:b]))
            fill_range(out, a, b)
            i = nx
        elif c == '/':
            if prev != '$' and regex_start(i):
                a, b, nx = read_delim(i, '/')
                fill_range(out, a, b)
                i = nx
                while i < n and src[i].isalpha():
                    i += 1
            else:
                i += 1
        elif c == '<' and src.startswith('<<', i) and _PERL_HEREDOC.match(src, i):
            m = _PERL_HEREDOC.match(src, i)
            pending.append((m.group(2) or m.group(3) or m.group(4), bool(m.group(1))))
            i = m.end()
        elif c.isalpha() or c == '_':
            w = _WORD.match(src, i).group()
            e = i + len(w)
            if w in _QUOTE_OPS and prev not in ('$', '@', '%', '&', ':', '-') \
                    and not (prev == '>' and i > 1 and src[i - 2] == '-'):
                j, sp = e, False
                while j < n and src[j] in ' \t':
                    j += 1
                    sp = True
                d = src[j] if j < n else ''
                if d and not (d.isalnum() or d.isspace() or d in '_,;)}]>=-.' or (sp and d == '#')):
                    a, b, nx = read_delim(j, d)
                    if w in ('s', 'tr', 'y'):
                        if d in _BRACKETS:
                            while nx < n and src[nx].isspace():
                                nx += 1
                            if nx < n:
                                _, _, nx = read_delim(nx, src[nx])
                        else:
                            _, _, nx = read_delim(nx - 1, d)
                    while nx < n and src[nx].isalpha():
                        nx += 1
                    if w == 'qx':
                        specials.append((i, src[a:b]))
                    fill_range(out, i, nx)
                    i = nx
                    continue
            if w in ('__END__', '__DATA__') and (i == 0 or prev == '\n'):
                fill_range(out, i, n, ' ')
                break
            i = e
        else:
            i += 1
    return ''.join(out), specials


def extract_perl(prog, path, text):
    m, specials = mask_perl(text)
    lines, stem = Lines(text), module_stem(path)
    pkgs = [(pm.start(), pm.group(1)) for pm in _PERL_PKG.finditer(m)]
    funcs = []
    for sm in _PERL_SUB.finditer(m):
        o = sm.end() - 1
        name = sm.group(1).replace("'", '::')
        funcs.append((name, sm.start(1), o, match_close(m, o)))
    excl = [(o, c + 1) for _, _, o, c in funcs]

    def calls_in(lo, hi, ex):
        seg = region(m, lo, hi, ex)
        found = {}

        def add(s, name, qual, full):
            if s not in found and name not in PERL_KW:
                found[s] = (name, qual, full)

        for mm in _P_METH.finditer(seg):
            q, nm = mm.group(1), mm.group(2)
            qual = '?' if q in (')', ']', '}') else q.lstrip('$')
            if '::' in nm:
                qual, nm = nm.rsplit('::', 1)
            add(mm.start(2), nm, qual, '%s->%s' % (q, mm.group(2)))
        for mm in _P_AMP.finditer(seg):
            nm = mm.group(1)
            qual = None
            if '::' in nm:
                qual, nm = nm.rsplit('::', 1)
            add(mm.start(1), nm, qual, mm.group(1))
        for mm in _P_FUNC.finditer(seg):
            s = mm.start(1)
            if _P_SUBPRE.search(seg[max(0, s - 12):s]):
                continue
            nm, qual = mm.group(1), None
            if '::' in nm:
                qual, nm = nm.rsplit('::', 1)
            add(s, nm, qual, mm.group(1))
        names = sorted({f.name for f in prog.funcs if f.lang == 'perl' and not f.top},
                       key=len, reverse=True)
        for words in (names, sorted(PERL_BUILTINS)):
            if not words:
                continue
            rx = re.compile(r'(?<![\w$@%&>:{\\])(?:' + '|'.join(re.escape(w) for w in words)
                            + r')\b(?!\s*=>)(?!::)')
            for mm in rx.finditer(seg):
                s = mm.start()
                if _P_SUBPRE.search(seg[max(0, s - 12):s]):
                    continue
                nxt = seg[mm.end():].lstrip()[:1]
                if seg[max(0, s - 1):s] == '{' and nxt == '}':
                    continue
                add(s, mm.group(), None, mm.group())
        out = []
        for s in sorted(found):
            name, qual, full = found[s]
            ap = lo + s
            c = Call(name, ap, lines(ap), qual=qual, full=full)
            if qual is None and name in ('system', 'exec', 'open', 'readpipe'):
                e = s + len(name)
                while e < len(seg) and seg[e] in ' \t':
                    e += 1
                if e < len(seg) and seg[e] == '(':
                    spans = split_args(seg, e + 1, match_close(seg, e, '(', ')'))
                else:
                    spans = split_args(seg, e, stmt_end(seg, e))
                raw = [text[lo + a:lo + b] for a, b in spans]
                if name == 'open':
                    lits = [literal(r) for r in raw]
                    cmd = None
                    if len(lits) >= 3 and lits[1] and lits[1].strip() in ('-|', '|-'):
                        cmd = ' '.join(x if x is not None else '?' for x in lits[2:])
                    elif len(lits) >= 2 and lits[-1] and (
                            lits[-1].strip().startswith('|') or lits[-1].strip().endswith('|')):
                        cmd = lits[-1].strip().strip('|').strip()
                    if cmd:
                        c.kind, c.via, c.detail = 'sys', 'open', cmd
                else:
                    c.kind, c.via = 'sys', name
                    c.detail = ' '.join(arg_text(r) for r in raw) or '?'
            out.append(c)
        for pos, cmd in specials:
            if lo <= pos < hi and not any(a <= pos < b for a, b in ex):
                out.append(Call('`', pos, lines(pos), kind='sys', via='`', detail=cmd))
        annotate([(c.pos - lo, c) for c in out], seg, 'perl')
        return out

    def pkg_at(off):
        cls = None
        for p, name in pkgs:
            if p < off:
                cls = name
        return cls

    for name, npos, o, c in funcs:
        cls = pkg_at(npos)
        if '::' in name:
            cls, name = name.rsplit('::', 1)
        inner = [(a, b) for a, b in excl if o < a and b <= c]
        f = Func(name, path, lines(npos), 'perl', cls=cls, module=stem)
        prog.add(f, thunk=lambda o=o, c=c, inner=inner: calls_in(o + 1, c, inner))
    top = Func(os.path.basename(path), path, 1, 'perl', module=stem, top=True)
    prog.add(top, thunk=lambda: calls_in(0, len(m), excl))


# -------------------------------------------------------------------- bash --
BASH_BUILTINS = set('''echo cd read printf export local declare typeset readonly set unset shift return
exit eval source . trap wait type alias unalias let pwd pushd popd exec getopts mapfile readarray
command builtin ulimit umask hash jobs fg bg dirs enable help history bind caller compgen complete
compopt disown fc logout shopt suspend times kill break continue test'''.split())
WRAPPERS = {'sudo', 'nohup', 'env', 'time', 'nice', 'exec', 'command', 'xargs', 'timeout', 'stdbuf',
            'bash', 'sh', 'zsh', 'ksh', 'dash', 'node', 'php-cli', 'env2', 'powershell', 'pwsh',
            'powershell.exe', 'pwsh.exe', 'cmd', 'cmd.exe'}
_BASH_KEEP = {'if', 'then', 'else', 'elif', 'while', 'until', 'do', '!', '{', 'time', 'coproc'}
_BASH_END = {'fi', 'done', 'esac', '}'}
_BASH_IGN = {'[', ']', ':', 'true', 'false'}
_BASH_FUNC = re.compile(
    r'(?m)(?:^[ \t]*function[ \t]+([A-Za-z_][\w:.@-]*)[ \t]*(?:\([ \t]*\))?[ \t\n]*\{'
    r'|(?:^|(?<=[;&|{(]))[ \t]*([A-Za-z_][\w:.@-]*)[ \t]*\([ \t]*\)[ \t\n]*\{)')
_HEREDOC = re.compile(r'<<(-?)[ \t]*(["\']?)([A-Za-z_]\w*)\2')
_REDIR = re.compile(r'(?:&>>|&>|>>|>&|<&|<<<|<<-|<<|<>|>\||>|<)-?')
_ASSIGN = re.compile(r'[A-Za-z_]\w*(\[[^\]]*\])?\+?=')
_CMDWORD = re.compile(r'[A-Za-z0-9_./~+@%:-][\w./~+@%:,=-]*$')
_FDEF_AFTER = re.compile(r'[ \t]*\([ \t]*\)')
_WORD_STOP = set(' \t\n;|&()<>`')


def mask_bash(src):
    n, out, stack, heredocs, i = len(src), list(src), [], [], 0
    while i < n:
        c = src[i]
        top = stack[-1][0] if stack else None
        if top == 'dq':
            if c == '\\':
                fill_range(out, i, i + 2)
                i += 2
                continue
            if c == '"':
                stack.pop()
            elif c == '$' and src.startswith('$(', i):
                stack.append(['cmd', 1])
                i += 2
                continue
            elif c == '`':
                stack.append(['bt'])
            elif c != '\n':
                out[i] = FILL
            i += 1
            continue
        if c == '\\':
            if i + 1 < n and src[i + 1] == '\n':
                out[i] = out[i + 1] = ' '
            else:
                fill_range(out, i, i + 2)
            i += 2
        elif c == "'":
            j = i + 1
            if i and src[i - 1] == '$':
                while j < n and src[j] != "'":
                    j += 2 if src[j] == '\\' else 1
            else:
                j = src.find("'", j)
                j = n if j < 0 else j
            fill_range(out, i + 1, j)
            i = j + 1
        elif c == '"':
            stack.append(['dq'])
            i += 1
        elif c == '#' and (i == 0 or src[i - 1] in ' \t\n;&|()'):
            j = src.find('\n', i)
            j = n if j < 0 else j
            fill_range(out, i, j, ' ')
            i = j
        elif c == '$' and src.startswith('$(', i):
            stack.append(['cmd', 1])
            i += 2
        elif c == '(' and top == 'cmd':
            stack[-1][1] += 1
            i += 1
        elif c == ')' and top == 'cmd':
            stack[-1][1] -= 1
            if stack[-1][1] == 0:
                stack.pop()
            i += 1
        elif c == '`':
            if top == 'bt':
                stack.pop()
            else:
                stack.append(['bt'])
            i += 1
        elif c == '<' and src.startswith('<<', i) and not src.startswith('<<<', i) \
                and _HEREDOC.match(src, i):
            m = _HEREDOC.match(src, i)
            heredocs.append((m.group(3), m.group(1) == '-'))
            i = m.end()
        elif c == '\n' and heredocs:
            i += 1
            for tag, dash in heredocs:
                while i < n:
                    j = src.find('\n', i)
                    j = n if j < 0 else j
                    line = src[i:j]
                    done = (line.lstrip('\t') if dash else line) == tag
                    fill_range(out, i, j, ' ' if done else FILL)
                    i = j + 1
                    if done:
                        break
            heredocs = []
        else:
            i += 1
    return ''.join(out)


_REDIR_TXT = re.compile(r'(?:(?<=\s)|^)(?:\d*|&)(?:>>|>\||>&|>|<<<|<<-|<<|<&|<)\s*\S+')


def clean_args(raw_o, raw_m):
    """arguments of a command: original text minus redirections (found in the masked text)"""
    # comments / line continuations were blanked in the masked text: blank them here too
    raw_o = ''.join(' ' if (m == ' ' and not o.isspace()) else o for o, m in zip(raw_o, raw_m))
    parts, last = [], 0
    for m in _REDIR_TXT.finditer(raw_m):
        parts += [raw_o[last:m.start()], ' ']
        last = m.end()
    parts.append(raw_o[last:])
    return collapse(''.join(parts).replace('\\\n', ' '))


def scan_bash(seg, base, orig, lines):
    """find command words in masked bash text `seg` (which starts at offset `base`)"""
    n, i = len(seg), 0
    calls, pend, stack = [], [], []
    at, in_cond, cond_par, skip_name = True, False, 0, False
    case_stage = case_depth = 0
    expect_pat = False
    fr = []                 # control frames [kind, reason, token]: if / loop / case / sub
    toks = itertools.count()
    dead = None             # (len(fr), token) once an unconditional exit / return was seen
    sc = None               # '&&' / '||' while the rest of an and-or list is being read
    last_op = False

    def reasons():
        return tuple(f[1] for f in fr if f[1]) + ((sc,) if sc else ())

    def settle():
        nonlocal dead
        if dead is not None and (len(fr) < dead[0] or (len(fr) == dead[0] and dead[0]
                                                      and fr[-1][2] != dead[1])):
            dead = None

    def mark_dead():
        nonlocal dead
        dead = (len(fr), fr[-1][2] if fr else None)

    def frame(kind, reason=None):
        fr.append([kind, reason, next(toks)])

    def set_reason(kind, reason):
        if fr and fr[-1][0] == kind:
            fr[-1][1], fr[-1][2] = reason, next(toks)
            settle()

    def pop_frame(kind):
        if fr and fr[-1][0] == kind:
            fr.pop()
            settle()

    def kw_open(w):
        nonlocal sc
        if w == 'if':
            frame('if')
        elif w == 'then':
            set_reason('if', 'elif' if fr and fr[-1][1] == 'elif' else 'if')
            sc = None
        elif w == 'elif':
            set_reason('if', 'elif')
        elif w == 'else':
            set_reason('if', 'else')
        elif w in ('while', 'until'):
            frame('loop')
        elif w == 'do':
            set_reason('loop', 'loop')
            sc = None

    def kw_close(w):
        nonlocal case_depth
        if w == 'fi':
            pop_frame('if')
        elif w == 'done':
            pop_frame('loop')
        elif w == 'esac':
            pop_frame('case')
            case_depth -= 1

    def push(kind):
        # a nested command context starts fresh: not inside [[ ]] even if the outer one is
        nonlocal at, in_cond, cond_par
        stack.append((kind, at, in_cond, cond_par, sc))
        frame('sub')
        at, in_cond, cond_par = True, False, 0

    def pop():
        nonlocal at, in_cond, cond_par, sc
        _, at, in_cond, cond_par, sc = stack.pop()
        while fr and fr.pop()[0] != 'sub':
            pass
        settle()

    def add_trap(c):
        lit = literal(c.detail)
        if not lit or not lit.split():
            return
        sig = ' '.join(t for t in c.detail[len(lit) + 2:].split() if not t.startswith('-')) or '?'
        w = lit.split()
        h = Call(w[0], pos=c.pos, line=c.line, kind='cmd', detail=' '.join(w[1:]))
        h.cond, h.dead = c.cond + ('trap ' + sig,), c.dead
        calls.append(h)

    def finish(d, pos):
        nonlocal pend
        keep = []
        for p in pend:
            if p[2] >= d:
                c = calls[p[0]]
                c.detail = clean_args(orig[base + p[1]:base + pos], seg[p[1]:pos])
                if p[3] and (c.name != 'exec' or c.detail):
                    mark_dead()
                if c.name == 'trap':
                    add_trap(c)
            else:
                keep.append(p)
        pend = keep

    while i < n:
        c = seg[i]
        if c in ' \t':
            i += 1
        elif c == '\n':
            finish(len(stack), i)
            at = True
            if not last_op:
                sc = None
            i += 1
        elif seg.startswith('$((', i) or seg.startswith('((', i):
            k, d = i + (1 if c == '$' else 0), 0
            while k < n:
                if seg[k] == '(':
                    d += 1
                elif seg[k] == ')':
                    d -= 1
                    if d == 0:
                        break
                k += 1
            i = k + 1
            if c != '$':
                at = False
        elif (c == '$' and seg.startswith('$(', i)) or (c in '<>' and seg.startswith('(', i + 1)):
            push('sub')
            i += 2
        elif c == '`':
            if stack and stack[-1][0] == 'bt':
                finish(len(stack), i)
                pop()
            else:
                push('bt')
            i += 1
        elif c == '(':
            if expect_pat:
                pass
            elif in_cond:
                cond_par += 1
            else:
                push('sg')
            i += 1
        elif c == ')':
            if in_cond and cond_par > 0:
                cond_par -= 1
            elif expect_pat:
                expect_pat, at = False, True
                set_reason('case', 'case')
            elif stack:
                finish(len(stack), i)
                pop()
            else:
                at = True
            i += 1
        elif c == ';':
            finish(len(stack), i)
            k = 3 if seg.startswith(';;&', i) else 2 if seg.startswith(';;', i) or seg.startswith(';&', i) else 1
            if k > 1 and case_depth > 0:
                expect_pat = True
                set_reason('case', None)
            at, sc, last_op = True, None, False
            i += k
        elif c in '|&' and not seg.startswith('&>', i):
            finish(len(stack), i)
            j = i + 1
            while j < n and seg[j] in '|&':
                j += 1
            if not in_cond:
                at = True
                op = seg[i:j]
                if op in ('&&', '||'):
                    sc, last_op = op, True
                elif op == '&':
                    sc = None
                else:
                    last_op = True
            i = j
        elif c in '<>&':
            m = _REDIR.match(seg, i)
            i = m.end() if m else i + 1
            while i < n and seg[i] in ' \t':
                i += 1
            j = i
            while j < n and seg[j] not in _WORD_STOP:
                j += 1
            i = j
        else:
            j = i
            while j < n and seg[j] not in _WORD_STOP:
                if seg[j] == '$' and j > i and seg.startswith('$(', j):
                    break
                j += 1
            if j == i:
                i += 1
                continue
            w, ws, i = seg[i:j], i, j
            if skip_name:
                skip_name, at = False, True
            elif case_stage == 1:
                case_stage = 2
            elif case_stage == 2:
                case_stage = 0
                if w == 'in':
                    expect_pat, case_depth = True, case_depth + 1
                    frame('case')
            elif expect_pat:
                if w == 'esac':
                    expect_pat, at = False, False
                    kw_close('esac')
            elif in_cond:
                if w == ']]':
                    in_cond, cond_par, at = False, 0, False
            elif not at:
                pass
            elif w == '[[':
                in_cond, at = True, False
            elif w == 'function':
                skip_name = True
            elif w == 'case':
                case_stage, at = 1, False
            elif w in ('for', 'select'):
                at = False
                frame('loop')
            elif w in _BASH_KEEP:
                kw_open(w)
            elif w in _BASH_END or w in _BASH_IGN:
                kw_close(w)
                at = False
            elif _ASSIGN.match(w):
                pass
            elif _FDEF_AFTER.match(seg, i):
                i = _FDEF_AFTER.match(seg, i).end()
            elif not _CMDWORD.match(w):
                at = False
            else:
                c = Call(w, base + ws, lines(base + ws), kind='cmd')
                c.cond, c.dead = reasons(), dead is not None
                calls.append(c)
                pend.append([len(calls) - 1, i, len(stack),
                             w in ('exit', 'return', 'break', 'continue', 'exec') and sc is None])
                at, last_op = False, False
    finish(0, n)
    calls.sort(key=lambda c: c.pos)
    return calls


def extract_bash(prog, path, text):
    m, lines, stem = mask_bash(text), Lines(text), module_stem(path)
    funcs = []
    for fm in _BASH_FUNC.finditer(m):
        name = fm.group(1) or fm.group(2)
        if name in _BASH_KEEP or name in _BASH_END:
            continue
        o = fm.end() - 1
        funcs.append((name, fm.start(1 if fm.group(1) else 2), o, match_close(m, o)))
    excl = [(o, c + 1) for _, _, o, c in funcs]
    for name, npos, o, c in funcs:
        f = Func(name, path, lines(npos), 'bash', module=stem)
        inner = [(a, b) for a, b in excl if o < a and b <= c]
        f.calls = scan_bash(region(m, o + 1, c, inner), o + 1, text, lines)
        prog.add(f)
    top = Func(os.path.basename(path), path, 1, 'bash', module=stem, top=True)
    top.calls = scan_bash(region(m, 0, len(m), excl), 0, text, lines)
    prog.add(top)


# -------------------------------------------------------------- PowerShell --
PS_KW = set('''if elseif else while until for foreach switch do try catch finally function filter workflow
param return throw exit break continue trap begin process end in using class enum data dynamicparam
default parallel sequence inlinescript'''.split())
PS_PAREN_KW = {'if', 'elseif', 'while', 'until', 'for', 'foreach', 'switch', 'catch', 'trap'}
PS_ALIASES = set('''echo write cd chdir ls dir cat type cp copy mv move rm del erase rd rmdir md
mkdir ri sort select where foreach gc gci gi gl gm gp gps gsv sc si sl sp sv ni nv oh ft fl fw fc h
history kill ps pwd r rv sleep sls tee cls clear clv diff epal etsn gal ipcsv ipmo irm iwr icm man
more popd pushd measure compare group ogv sal spps spsv sasv gcm gwmi gv ac clc cvpa ren rni rnp nal
gu'''.split())
PS_RUN = {'start-process', 'start', 'saps', 'invoke-expression', 'iex', 'invoke-item', 'ii'}
PS_CMDLET = re.compile(r'^[A-Za-z]+-[A-Za-z]\w*$')
_PS_FUNC = re.compile(r'(?i)\b(?:function|filter|workflow)\s+(?:(?:global|script|local|private):)?'
                      r'([A-Za-z_][\w.-]*)\s*(?:\([^)]*\))?\s*\{')
_PS_WORD = re.compile(r'[A-Za-z_.\\/~][^\s;|&(){}\x01<>,\'"`$@\[\]=]*')
_PS_CALLOP = re.compile(r'(?:^|(?<=[;\n{}(|=]))[ \t]*&[ \t]*("\x01*"|\'\x01*\')')
_PS_DOT = re.compile(r'(?:^|(?<=[;\n{}(|]))[ \t]*\.[ \t]+([^\s;|&(){}\x01]+)')
_PS_STATIC = re.compile(r'\[([A-Za-z][\w.]*)\]::([A-Za-z_]\w*)\s*\(')
_PS_METHOD = re.compile(r'\$[\w:]+(?:\.\w+)*?\.([A-Za-z_]\w*)\s*\(')


def ps_is_lib(name):
    return bool(PS_CMDLET.match(name)) or name.lower() in PS_ALIASES


def mask_ps(src):
    n, out, stack, i = len(src), list(src), [], 0
    while i < n:
        c = src[i]
        top = stack[-1][0] if stack else None
        if top == 'dq':
            if c == '`':
                fill_range(out, i, i + 2)
                i += 2
            elif c == '"':
                if src.startswith('""', i):
                    fill_range(out, i, i + 2)
                    i += 2
                else:
                    stack.pop()
                    i += 1
            elif c == '$' and src.startswith('$(', i):
                stack.append(['cmd', 1])
                i += 2
            else:
                if c != '\n':
                    out[i] = FILL
                i += 1
            continue
        if c == '`':
            if i + 1 < n and src[i + 1] == '\n':
                out[i] = out[i + 1] = ' '
            else:
                fill_range(out, i, i + 2)
            i += 2
        elif c == '<' and src.startswith('<#', i):
            j = src.find('#>', i + 2)
            j = n if j < 0 else j + 2
            fill_range(out, i, j, ' ')
            i = j
        elif c == '#' and (i == 0 or src[i - 1] in ' \t\n;{}()|,'):
            j = src.find('\n', i)
            j = n if j < 0 else j
            fill_range(out, i, j, ' ')
            i = j
        elif c == '@' and src[i + 1:i + 2] in ('"', "'") and re.match(r'[ \t]*\n', src[i + 2:i + 60]):
            q = src[i + 1]
            e = re.compile(r'(?m)^' + q + '@').search(src, i + 2)
            fill_range(out, i + 2, e.start() if e else n)
            i = e.end() if e else n
        elif c == "'":
            j = i + 1
            while j < n:
                if src[j] == "'":
                    if src.startswith("''", j):
                        j += 2
                        continue
                    break
                j += 1
            fill_range(out, i + 1, j)
            i = j + 1
        elif c == '"':
            stack.append(['dq'])
            i += 1
        elif c == '$' and src.startswith('$(', i):
            stack.append(['cmd', 1])
            i += 2
        elif c == '(' and top == 'cmd':
            stack[-1][1] += 1
            i += 1
        elif c == ')' and top == 'cmd':
            stack[-1][1] -= 1
            if stack[-1][1] == 0:
                stack.pop()
            i += 1
        else:
            i += 1
    return ''.join(out)


def _ps_cmd_end(seg, i):
    d, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c in '([{':
            d += 1
        elif c in ')]}':
            d -= 1
            if d < 0:
                return i
        elif d == 0 and (c in ';\n|' or seg.startswith('&&', i)):
            return i
        i += 1
    return n


def _ps_run_detail(name, args):
    toks = args.split()
    low = [t.lower() for t in toks]
    if name.lower() in ('invoke-expression', 'iex'):
        return args.strip('\'" ') or '?'
    for k, t in enumerate(low):
        if t in ('-filepath', '-path', '-literalpath') and k + 1 < len(toks):
            return toks[k + 1].strip('\'"')
    for t in toks:
        if not t.startswith('-'):
            return t.strip('\'"')
    return '?'


def scan_ps(seg, base, orig, lines):
    found = {}                                   # offset in seg -> Call

    def args_of(e):
        end = _ps_cmd_end(seg, e)
        return clean_args(orig[base + e:base + end], seg[e:end])

    def command(s, name, e):
        args = args_of(e)
        if name.lower() in PS_RUN:
            c = Call(name, base + s, lines(base + s), kind='sys', via=name,
                     detail=_ps_run_detail(name, args))
        else:
            c = Call(name, base + s, lines(base + s), kind='cmd', detail=args)
        found.setdefault(s, c)

    for m in _PS_CALLOP.finditer(seg):                         # & "c:\path\tool.exe" args
        s, e = m.start(1), m.end(1)
        tgt = orig[base + s + 1:base + e - 1].strip()
        if tgt and not tgt.startswith('$'):
            command(s, tgt, e)
    for m in _PS_DOT.finditer(seg):                            # . .\lib.ps1
        found.setdefault(m.start(1), Call('.', base + m.start(1), lines(base + m.start(1)),
                                          kind='cmd', detail=m.group(1)))
    for m in _PS_WORD.finditer(seg):
        s, e, w = m.start(), m.end(), m.group()
        if w in ('.', '..') or w.endswith(':') or w.lower() in PS_KW:
            continue
        k = s - 1
        while k >= 0 and seg[k] in ' \t':
            k -= 1
        pc = seg[k] if k >= 0 else '\n'
        if pc not in ';\n{}(|&=':
            continue
        if pc == '(':                                         # Name( ... ) is a call, not a group
            pm = re.search(r'([\w\]]+)$', seg[max(0, k - 24):k])
            if pm and pm.group(1).lower() not in PS_PAREN_KW:
                continue
        nxt = seg[_ws(seg, e):_ws(seg, e) + 2]
        if nxt[:1] == '=' and nxt != '==':
            continue
        if nxt[:1] == '{' and not PS_CMDLET.match(w):         # switch label
            continue
        command(s, w, e)
    for m in _PS_STATIC.finditer(seg):
        s = m.start()
        found.setdefault(s, Call(m.group(2), base + s, lines(base + s), qual='?', lib=True,
                                 full='[%s]::%s' % (m.group(1), m.group(2))))
    for m in _PS_METHOD.finditer(seg):
        s = m.start(1)
        found.setdefault(s, Call(m.group(1), base + s, lines(base + s), qual='?', lib=True,
                                 full='$obj.' + m.group(1)))
    calls = [found[s] for s in sorted(found)]
    annotate([(c.pos - base, c) for c in calls], seg, 'powershell')
    return calls


def extract_powershell(prog, path, text):
    m, lines, stem = mask_ps(text), Lines(text), module_stem(path)
    funcs = []
    for fm in _PS_FUNC.finditer(m):
        o = fm.end() - 1
        funcs.append((fm.group(1), fm.start(1), o, match_close(m, o)))
    excl = [(o, c + 1) for _, _, o, c in funcs]
    for name, npos, o, c in funcs:
        f = Func(name, path, lines(npos), 'powershell', module=stem)
        inner = [(a, b) for a, b in excl if o < a and b <= c]
        f.calls = scan_ps(region(m, o + 1, c, inner), o + 1, text, lines)
        prog.add(f)
    top = Func(os.path.basename(path), path, 1, 'powershell', module=stem, top=True)
    top.calls = scan_ps(region(m, 0, len(m), excl), 0, text, lines)
    prog.add(top)


# ------------------------------------------------------------------ loading --
EXT = {'.sh': 'bash', '.bash': 'bash', '.ksh': 'bash', '.zsh': 'bash', '.py': 'python',
       '.php': 'php', '.phtml': 'php', '.inc': 'php', '.pl': 'perl', '.pm': 'perl',
       '.t': 'perl', '.c': 'c', '.h': 'c', '.ps1': 'powershell', '.psm1': 'powershell'}
SHELL_DOTFILES = {'.bash_profile', '.bashrc', '.profile', '.bash_login', '.bash_logout',
                  '.bash_aliases', '.zshrc', '.zprofile', '.zshenv', 'bash_profile', 'bashrc'}
EXTRACT = {'bash': extract_bash, 'python': extract_python, 'php': extract_php,
           'perl': extract_perl, 'c': extract_c, 'powershell': extract_powershell}


def module_stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def detect_lang(path, text):
    ext = os.path.splitext(path)[1].lower()
    if ext in EXT:
        return EXT[ext]
    if os.path.basename(path) in SHELL_DOTFILES:
        return 'bash'
    m = re.match(r'#!\s*(\S+)(?:\s+(\S+))?', text)
    if m:
        prog = os.path.basename(m.group(1))
        if prog == 'env' and m.group(2):
            prog = m.group(2)
        for key, lang in (('python', 'python'), ('perl', 'perl'), ('php', 'php'), ('pwsh', 'powershell'),
                          ('powershell', 'powershell'), ('bash', 'bash'),
                          ('zsh', 'bash'), ('ksh', 'bash'), ('dash', 'bash'), ('sh', 'bash')):
            if prog.startswith(key):
                return lang
    return None


def read_text(path):
    with open(path, 'rb') as fh:
        raw = fh.read()
    try:
        s = raw.decode('utf-8')
    except UnicodeDecodeError:
        s = raw.decode('latin-1')
    return s.replace('\r\n', '\n').replace('\r', '\n')


def expand(paths, recursive=False):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for d, dirs, files in os.walk(p):
                dirs[:] = sorted(x for x in dirs if not x.startswith('.') and x != 'BAK') \
                    if recursive else []
                out += [os.path.join(d, f) for f in sorted(files)
                        if os.path.splitext(f)[1].lower() in EXT]
        else:
            out.append(p)
    return out


def load_one(prog, p, lang_override=None):
    """parse one more file into prog; returns its language or None"""
    text = read_text(p)
    lang = lang_override or detect_lang(p, text)
    if not lang:
        return None
    prog.stems.add(module_stem(p))
    EXTRACT[lang](prog, p, text)
    return lang


def load(paths, lang_override=None):
    prog = Program()
    files = []
    for p in paths:
        try:
            text = read_text(p)
        except OSError as e:
            warn('%s: %s' % (p, e.strerror))
            continue
        lang = lang_override or detect_lang(p, text)
        if not lang:
            warn('%s: cannot tell the language (use --lang)' % p)
            continue
        files.append((p, text, lang))
        prog.stems.add(module_stem(p))
    for p, text, lang in files:
        try:
            EXTRACT[lang](prog, p, text)
        except SyntaxError as e:
            warn('%s: syntax error line %s: %s' % (p, e.lineno, e.msg))
    prog.finalize()
    return prog, [f[0] for f in files]


def warn(msg):
    sys.stderr.write('calltree: %s\n' % msg)


# --------------------------------------------------------------------- tree --
class Node:
    __slots__ = ('kind', 'text', 'loc', 'count', 'kids', 'trunc', 'via', 'cond', 'dead')

    def __init__(self, kind, text, loc='', count=1, kids=None, trunc=False, via=None,
                 cond=(), dead=False):
        self.kind, self.text, self.loc, self.count = kind, text, loc, count
        self.kids, self.trunc, self.via = kids if kids is not None else [], trunc, via
        self.cond, self.dead = cond, dead


def sys_text(c):
    return collapse('%s %s' % (c.name, c.detail)) if c.kind == 'cmd' else c.detail


def sys_wanted(c, o):
    if o.only_cmds is None:
        return True
    toks = sys_text(c).split()
    return bool(toks) and os.path.basename(toks[0]) in o.only_cmds


def merge_kids(kids):
    seen, out = {}, []
    for k in kids:
        key = (k.kind, k.text, k.via, k.cond, k.dead)
        if key in seen:
            seen[key].count += k.count
            if not seen[key].kids:
                seen[key].kids = k.kids
        else:
            seen[key] = k
            out.append(k)
    return out


def build(prog, f, depth, path, o):
    if o.max_depth is not None and depth >= o.max_depth:
        return Node('func', f.qname, f.loc, trunc=bool(f.calls))
    groups, order = {}, []
    for c in f.calls:
        cat, t = prog.classify(c, f)
        flags = (c.cond, c.dead)
        if cat == 'func':
            key = ('f', id(t), flags)
        elif cat == 'script':
            key = ('x', id(t[0]), t[1], flags)
        elif cat == 'sys':
            key = ('s', sys_text(c), c.via, flags)
        else:
            key = ('l', c.full or c.name, flags)
        g = groups.get(key)
        if g:
            g[3] += 1
        else:
            g = groups[key] = [cat, t, c, 1]
            order.append(g)
    kids = []
    for cat, t, c, n in order:
        if cat == 'sys':
            if o.show_sys and sys_wanted(c, o):
                kids.append(Node('sys', sys_text(c), count=n, via=c.via, cond=c.cond, dead=c.dead))
        elif cat == 'lib':
            if o.show_func and o.show_lib:
                kids.append(Node('lib', c.full or c.name, count=n, cond=c.cond, dead=c.dead))
        elif cat == 'script':
            top, args = t
            text = collapse('%s %s' % (top.name, args))
            if top in path:
                kids.append(Node('rec', text, '', n, cond=c.cond, dead=c.dead))
                continue
            sub = build(prog, top, depth + 1, path | {top}, o)
            sub.kind, sub.text, sub.loc, sub.via, sub.count = 'script', text, '', top.lang, n
            sub.cond, sub.dead = c.cond, c.dead
            kids.append(sub)
        elif t in path:
            if o.show_func:
                kids.append(Node('rec', t.qname, t.loc, n, cond=c.cond, dead=c.dead))
        elif o.show_func:
            sub = build(prog, t, depth + 1, path | {t}, o)
            sub.count, sub.cond, sub.dead = n, c.cond, c.dead
            kids.append(sub)
        else:                       # functions hidden: show what they call, in place,
            for k in build(prog, t, depth, path | {t}, o).kids:     # under the call site's flags
                k.cond, k.dead = c.cond + k.cond, k.dead or c.dead
                kids.append(k)
    if not o.show_func:
        kids = merge_kids(kids)
    return Node('func', f.qname, f.loc, kids=kids)


def called_set(prog):
    """every function / script that something else calls (loads scripts on the way)"""
    called = set()
    while True:
        n = len(prog.funcs)
        for f in list(prog.funcs):
            for c in f.calls:
                cat, t = prog.classify(c, f)
                if cat == 'func' and t is not f:
                    called.add(t)
                elif cat == 'script' and t[0] is not f:
                    called.add(t[0])
        if len(prog.funcs) == n:
            return called


def pick_roots(prog, o):
    called = called_set(prog)
    free = lambda fs: [f for f in fs if f not in called and not f.top]
    roots = []
    if o.entry:
        for e in o.entry:
            hits = [f for f in prog.funcs if not f.top and e in (f.name, f.qname, f.cls and '%s::%s' % (f.cls, f.name))]
            if not hits:
                warn('no function named %r found' % e)
            roots += hits
        return roots
    for p in prog.paths:
        fs = [f for f in prog.funcs if f.file == p and not f.top]
        top = [f for f in prog.tops if f.file == p]
        lang = (top[0].lang if top else fs[0].lang if fs else None)
        if lang == 'c':
            roots += [f for f in fs if f.name == 'main']
        else:
            if top and top[0].calls:
                # with several files, one that another file runs is shown under its caller
                if len(prog.paths) == 1 or top[0] not in called:
                    roots.append(top[0])
    if not roots and len(prog.paths) > 1:
        roots = [t for t in prog.tops if t.file in prog.paths and t.calls]
    if o.all:
        seen = set(roots)
        roots += [f for f in free(prog.funcs) if f not in seen]
    return roots


# ---------------------------------------------------------------- rendering --
class Style:
    def __init__(self, on, ascii_):
        self.on, self.ascii = on, ascii_

    def __call__(self, code, text):
        return '\x1b[%sm%s\x1b[0m' % (code, text) if self.on and text else text

    def conn(self, last):
        if self.ascii:
            return ('`-- ' if last else '|-- '), ('    ' if last else '|   ')
        return ('└── ' if last else '├── '), ('    ' if last else '│   ')


COL_FUNC, COL_LIB, COL_SYS, COL_REC, COL_ROOT, COL_DIM = '1;32', '36', '1;31', '33', '1;4', '2'
COL_COND, COL_DEAD = '33', '1;35'


def label(n, st, o, root):
    if root:
        s = st(COL_ROOT, n.text)
        return s + (st(COL_DIM, '  ' + n.loc) if o.loc and n.kind == 'func' and n.loc and not n.text.endswith(
            n.loc.split(':')[0]) else '')
    if n.kind in ('func', 'script'):
        s = st(COL_FUNC, n.text)
        if n.kind == 'script':
            s += st(COL_DIM, ' [%s]' % n.via)
        elif o.loc:
            s += st(COL_DIM, ' ' + n.loc)
        if n.trunc:
            s += st(COL_DIM, ' ...' if st.ascii else ' …')
    elif n.kind == 'lib':
        s = st(COL_LIB, n.text)
    elif n.kind == 'sys':
        txt = n.text if len(n.text) <= o.width else n.text[:o.width - 1] + ('~' if st.ascii else '…')
        s = st(COL_SYS, '$ ' + txt)
        if n.via:
            s += st(COL_DIM, ' [%s]' % n.via)
    else:
        s = st(COL_REC, n.text + (' (recursive)' if st.ascii else ' ↻')) + (st(COL_DIM, ' ' + n.loc) if o.loc and n.loc else '')
    if n.dead:
        s += st(COL_DEAD, ' [UNREACHABLE]')
    if n.cond:
        why = [r for i, r in enumerate(n.cond) if i == 0 or r != n.cond[i - 1]]
        s += st(COL_COND, ' [? ' + ' > '.join(why) + ']')
    if n.count > 1:
        s += st(COL_DIM, ' x%d' % n.count if st.ascii else ' ×%d' % n.count)
    return s


def render(n, st, o, out, prefix='', last=True, root=False):
    if root:
        out.append(label(n, st, o, True))
        child = ''
    else:
        c, child = st.conn(last)
        out.append(st(COL_DIM, prefix + c) + label(n, st, o, False))
        child = prefix + child
    for i, k in enumerate(n.kids):
        render(k, st, o, out, child, i == len(n.kids) - 1)


def legend(st):
    return '\n'.join([
        'Legend:',
        '  ' + st(COL_FUNC, 'name') + st(COL_DIM, ' file:line') + '    internal function (followed)',
        '  ' + st(COL_FUNC, 'script args') + st(COL_DIM, ' [lang]') + '  another scanned script run as a command (followed)',
        '  ' + st(COL_LIB, 'name') + '              library / builtin call (not followed)',
        '  ' + st(COL_SYS, '$ command') + st(COL_DIM, ' [via]') + '  system(), exec, backticks, external command',
        '  ' + st(COL_REC, 'name ↻') + '            recursive call (not followed again)',
        '  ' + st(COL_COND, '[? if]') + '            only sometimes runs: if / else / elif / case / loop / && / || / ?: / and / or / except / trap / #ifdef',
        '  ' + st(COL_DEAD, '[UNREACHABLE]') + '    can never run: after exit / return / die / break, if (0), #if 0',
        '  ' + st(COL_DIM, 'x3') + '                 identical calls in one function, collapsed',
        '  ' + st(COL_DIM, '…') + '                  more calls below, hidden by --max-depth',
    ])


# ---------------------------------------------------------------------- cli --
def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='calltree',
        description='Static call tree for bash, python, php, perl, PowerShell and C sources.',
        epilog='With neither -f nor -s both kinds of call are shown. With -s alone, function '
               'nodes are left out and what they call is shown in place (script -> script -> '
               'command). A command that runs another script (also via php/python/bash ...) is '
               'looked up next to the input files and followed, whatever its language.')
    ap.add_argument('files', nargs='*', help='source files or directories')
    ap.add_argument('-d', '--max-depth', type=int, metavar='N',
                    help='show at most N levels of calls below each root')
    ap.add_argument('-f', '--functions', action='store_true',
                    help='show function calls (internal + library)')
    ap.add_argument('-s', '--system', action='store_true',
                    help='show system calls (system/exec/backticks/popen, bash external commands)')
    ap.add_argument('-e', '--entry', action='append', metavar='NAME',
                    help='start from function NAME (repeatable) instead of the top-level code / main')
    ap.add_argument('-l', '--lang', choices=sorted(EXTRACT), help='force the language of all files')
    ap.add_argument('-r', '--recursive', action='store_true',
                    help='scan directory arguments recursively (default: top level only)')
    ap.add_argument('-I', '--include', action='append', default=[], metavar='DIR',
                    help='also look in DIR for scripts that are run by name (repeatable); the '
                         "directory of each input file is always searched")
    ap.add_argument('--only-cmd', metavar='LIST',
                    help='of the plain commands, show only these (comma separated); '
                         'calls to scanned scripts are always shown')
    ap.add_argument('--scripts-only', action='store_true',
                    help='show only calls to scanned scripts, no other commands')
    ap.add_argument('--no-lib', action='store_true', help='hide library / builtin calls')
    ap.add_argument('--all', action='store_true', help='also show functions that nobody calls, each as an extra root')
    ap.add_argument('--no-loc', action='store_true', help='do not show file:line')
    ap.add_argument('-w', '--width', type=int, default=70, help='truncate command text (default 70)')
    ap.add_argument('--color', choices=('auto', 'always', 'never'), default='auto')
    ap.add_argument('--no-color', action='store_const', const='never', dest='color')
    ap.add_argument('--ascii', action='store_true', help='plain ASCII tree lines')
    ap.add_argument('--legend', action='store_true', help='print the colour legend and exit')
    o = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding='utf-8', newline=chr(10))
    except Exception:
        pass
    sys.setrecursionlimit(20000)
    color = o.color == 'always' or (o.color == 'auto' and sys.stdout.isatty()
                                    and not os.environ.get('NO_COLOR'))
    st = Style(color, o.ascii)
    if o.legend:
        print(legend(st))
        return 0
    if not o.files:
        ap.error('no input files')
    if not o.functions and not o.system:
        o.functions = o.system = True
    o.show_func, o.show_sys, o.show_lib = o.functions, o.system, not o.no_lib
    o.loc = not o.no_loc
    if o.max_depth is not None and o.max_depth < 0:
        ap.error('--max-depth must be >= 0')

    o.only_cmds = set() if o.scripts_only else (
        {c.strip() for c in o.only_cmd.split(',') if c.strip()} if o.only_cmd else None)

    paths = expand(o.files, o.recursive)
    prog, prog.paths = load(paths, o.lang)
    for d in [os.path.dirname(p) or '.' for p in prog.paths] + o.include:
        if d not in prog.search_dirs:
            prog.search_dirs.append(d)
    roots = pick_roots(prog, o)
    if not roots:
        warn('nothing to show: no top-level calls or main() - name a function with -e FUNC, '
             'or use --all to list functions that nobody calls')
        return 1
    out = []
    for r in roots:
        node = build(prog, r, 0, {r}, o)
        node.text = r.name if r.top else r.qname
        if r.top:
            node.loc = ''
        render(node, st, o, out, root=True)
        out.append('')
    print('\n'.join(out).rstrip('\n'))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)
