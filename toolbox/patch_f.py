s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:90])
    s = s.replace(a, b)

# ---------------- flow(): powershell flavour
rep("""_FALSE = {'0', 'false', 'FALSE', 'False', 'NULL', 'null'}""",
r"""_FALSE = {'0', 'false', 'FALSE', 'False', 'NULL', 'null', '$false', '$FALSE', '$False', '$null'}
# PowerShell: keywords are case-insensitive and `ForEach-Object` must not look like `foreach`
_CTL_PS = re.compile(r'(?<![\w$@%&>:.-])(if|elseif|else|while|until|for|foreach|switch|catch|do|trap)'
                     r'\b(?![-\w])', re.I)
_TERM_PS = re.compile(r'(?:(?<=[;{}\n])|(?<![\s\S]))[ \t]*(return|exit|throw|break|continue)\b(?![-\w])', re.I)
_SC_PS = re.compile(r'&&|\|\||(?<![\w-])-and\b|(?<![\w-])-or\b', re.I)
_PS_PIPE_BLOCK = re.compile(r'\|[ \t]*(foreach-object|foreach|%|where-object|where|\?)[ \t]*\{', re.I)""")

rep("def _stmt_extent(seg, i):", "def _stmt_extent(seg, i, rx=None):")
rep("""    n = len(seg)
    i = _ws(seg, i)
    if i >= n:
        return n
    if seg[i] == '{':
        return match_close(seg, i) + 1
    m = _CTL.match(seg, i)
    if m and m.group(1) not in ('case', 'default'):
        kw, j = m.group(1), m.end()
        if kw in ('else', 'do'):
            e = _stmt_extent(seg, j)
            if kw == 'do':
                k = _ws(seg, e)
                if seg.startswith(('while', 'until'), k):
                    e = stmt_end(seg, k) + 1
            return min(e, n)
        j = _ws(seg, j)
        if j < n and seg[j] == '(':
            j = match_close(seg, j, '(', ')') + 1
        e = _stmt_extent(seg, j)
        while kw in ('if', 'elseif', 'elsif', 'unless'):
            mm = _CTL.match(seg, _ws(seg, e))
            if not (mm and mm.group(1) in ('else', 'elseif', 'elsif')):
                break
            e = _stmt_extent(seg, mm.start())
        return min(e, n)
    return min(stmt_end(seg, i) + 1, n)""", """    rx = rx or _CTL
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
    return min(stmt_end(seg, i) + 1, n)""")

rep("""    conds, deads, n, elif_pos = [], [], len(seg), set()
    for m in _CTL.finditer(seg):
        kw, p, e = m.group(1), m.start(1), m.end(1)
        if kw in ('case', 'default'):
            if lang == 'perl':
                continue""", """    conds, deads, n, elif_pos = [], [], len(seg), set()
    ps = lang == 'powershell'
    rx = _CTL_PS if ps else _CTL
    for m in rx.finditer(seg):
        kw, p, e = m.group(1).lower(), m.start(1), m.end(1)
        if kw in ('case', 'default'):
            if lang in ('perl', 'powershell'):
                continue""")
rep("""            mm = _CTL.match(seg, k)
            if mm and mm.group(1) == 'if':
                elif_pos.add(k)
            else:
                conds.append((e, _stmt_extent(seg, e), 'else'))
            continue
        if kw == 'switch':
            continue""", """            mm = rx.match(seg, k)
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
                pm = re.compile(r'[^({;\\n]*\\(').match(seg, j)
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
            continue""")
rep("""        be = _stmt_extent(seg, hdr)
        if kw in ('elseif', 'elsif') or p in elif_pos:""", """        be = _stmt_extent(seg, hdr, rx)
        if kw in ('elseif', 'elsif') or p in elif_pos:""")
rep("""        if kw == 'do':
            continue
        q = p - 1""", """        if kw in ('do', 'trap'):
            continue
        q = p - 1""")
rep("""    for m in _TERM.finditer(seg):                                     # code after exit / return
        p = m.start(1)
        e = stmt_end(seg, p)""", """    for m in (_TERM_PS if ps else _TERM).finditer(seg):               # code after exit / return
        p = m.start(1)
        if ps:
            nl = re.compile(r'[;\\n}]').search(seg, p)
            e = nl.start() if nl else n
        else:
            e = stmt_end(seg, p)""")
rep("""    pat = {'c': _SC_C, 'php': _SC_PHP}.get(lang, _SC_PERL)           # && || ?: and or
    for m in pat.finditer(seg):
        op = m.group().lower()""", """    if ps:                                                            # | ForEach-Object { }
        for m in _PS_PIPE_BLOCK.finditer(seg):
            o = m.end() - 1
            conds.append((o, match_close(seg, o) + 1,
                          'loop' if m.group(1).lower() in ('foreach-object', 'foreach', '%') else 'filter'))
    pat = {'c': _SC_C, 'php': _SC_PHP, 'powershell': _SC_PS}.get(lang, _SC_PERL)   # && || ?: and or
    for m in pat.finditer(seg):
        op = m.group().lower().lstrip('-')""")
rep("""        conds.append((m.end(), _operand_end(seg, m.end(), op not in ('and', 'or')), _SC_NAME[op]))""",
    """        conds.append((m.end(), _operand_end(seg, m.end(), op not in ('and', 'or')), _SC_NAME[op]))""")

# ---------------- program: case-insensitive names, builtin test
rep("""        if f.top:
            self.tops.append(f)
        else:
            self.by_name.setdefault(f.name, []).append(f)""", """        if f.top:
            self.tops.append(f)
        else:
            self.by_name.setdefault(f.name.lower() if f.lang == 'powershell' else f.name,
                                    []).append(f)""")
rep("""        name = call.name
        if call.ctor:
            return self.ctor(name)""", """        name = call.name.lower() if cur.lang == 'powershell' else call.name
        if call.ctor:
            return self.ctor(name)""")
rep("""            if call.kind == 'cmd' and call.name in BASH_BUILTINS:
                if call.name in ('source', '.'):""", """            if call.kind == 'cmd' and (ps_is_lib(call.name) if cur.lang == 'powershell'
                                       else call.name in BASH_BUILTINS):
                if call.name in ('source', '.'):""")
rep("""        toks = [t.strip('\\'"') for t in text.split()[:12]]""", """        toks = [t.strip('\\'"').replace('\\\\', '/') for t in text.split()[:12]]""")
rep("""                if tok.startswith('-') or '=' in tok or tok.isdigit() or b in WRAPPERS:""",
    """                if tok.startswith('-') or '=' in tok or tok.isdigit() or b in WRAPPERS \\
                        or (len(tok) == 2 and tok[0] == '/'):""")
rep("""            'bash', 'sh', 'zsh', 'ksh', 'dash', 'node', 'php-cli', 'env2'}""",
    """            'bash', 'sh', 'zsh', 'ksh', 'dash', 'node', 'php-cli', 'env2', 'powershell', 'pwsh',
            'powershell.exe', 'pwsh.exe', 'cmd', 'cmd.exe'}""")

# ---------------- the powershell extractor
marker = "# ------------------------------------------------------------------ loading --"
ps = open('ps_section.txt', encoding='utf-8').read()
rep(marker, ps + marker)

rep("""       '.t': 'perl', '.c': 'c', '.h': 'c'}""", """       '.t': 'perl', '.c': 'c', '.h': 'c', '.ps1': 'powershell', '.psm1': 'powershell'}""")
rep("""           'perl': extract_perl, 'c': extract_c}""", """           'perl': extract_perl, 'c': extract_c, 'powershell': extract_powershell}""")
rep("""(('python', 'python'), ('perl', 'perl'), ('php', 'php'), ('bash', 'bash'),""",
    """(('python', 'python'), ('perl', 'perl'), ('php', 'php'), ('pwsh', 'powershell'),
                          ('powershell', 'powershell'), ('bash', 'bash'),""")
rep("description='Static call tree for bash, python, php, perl and C sources.',",
    "description='Static call tree for bash, python, php, perl, PowerShell and C sources.',")

# cosmetic: collapse repeated reasons (loop > loop) when printing
rep("""        s += st(COL_COND, ' [? ' + ' > '.join(n.cond) + ']')""",
    """        why = [r for i, r in enumerate(n.cond) if i == 0 or r != n.cond[i - 1]]
        s += st(COL_COND, ' [? ' + ' > '.join(why) + ']')""")
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
