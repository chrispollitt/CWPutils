s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:80])
    s = s.replace(a, b)

# tidy a silly expression from the python patch
rep("dead or k is True or guard and False)", "dead or k is True)")

marker = "# ----------------------------------------------------------------------- C --"
flow = r'''# ------------------------------------------------- control flow (C, PHP, Perl) --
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
_FALSE = {'0', 'false', 'FALSE', 'False', 'NULL', 'null'}


def _ws(seg, i):
    n = len(seg)
    while i < n and seg[i].isspace():
        i += 1
    return i


def _stmt_extent(seg, i):
    """end offset of the statement (or block) that starts at i"""
    n = len(seg)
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


def _operand_end(seg, i, stop_comma):
    d, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if c in '([{':
            d += 1
        elif c in ')]}':
            d -= 1
            if d < 0:
                return i
        elif d == 0 and (c == ';' or (stop_comma and c == ',')):
            return i
        i += 1
    return n


def flow(seg, lang):
    conds, deads, n, elif_pos = [], [], len(seg), set()
    for m in _CTL.finditer(seg):
        kw, p, e = m.group(1), m.start(1), m.end(1)
        if kw in ('case', 'default'):
            if lang == 'perl':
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
        if kw == 'do':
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
            mm = _CTL.match(seg, k)
            if mm and mm.group(1) == 'if':
                elif_pos.add(k)
            else:
                conds.append((e, _stmt_extent(seg, e), 'else'))
            continue
        if kw == 'switch':
            continue
        j = _ws(seg, e)
        cexpr, hdr = '', j
        if j < n and seg[j] == '(':
            ce = match_close(seg, j, '(', ')')
            cexpr, hdr = seg[j + 1:ce].strip(), ce + 1
        elif lang == 'perl' and kw in ('for', 'foreach'):
            pm = re.compile(r'[^({;]*\(').match(seg, j)
            if not pm:
                continue
            hdr = match_close(seg, pm.end() - 1, '(', ')') + 1
        else:
            continue
        be = _stmt_extent(seg, hdr)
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
    for m in _TERM.finditer(seg):                                     # code after exit / return
        p = m.start(1)
        e = stmt_end(seg, p)
        if lang == 'perl' and re.search(r'\b(if|unless|while|until|for|foreach)\b', seg[p:e]):
            continue
        if e + 1 < n:
            deads.append((e + 1, _dead_end(seg, e + 1)))
    pat = {'c': _SC_C, 'php': _SC_PHP}.get(lang, _SC_PERL)           # && || ?: and or
    for m in pat.finditer(seg):
        op = m.group().lower()
        if op == '?' and seg[m.end():m.end() + 1] == ':' and lang == 'php':
            pass
        conds.append((m.end(), _operand_end(seg, m.end(), op not in ('and', 'or')), _SC_NAME[op]))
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


'''
rep(marker, flow + marker)
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
