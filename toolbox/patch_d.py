s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:90])
    s = s.replace(a, b)

# ---- state + helpers
a = s.index("    case_stage = case_depth = 0\n    expect_pat = False\n\n    def push(kind):")
b = s.index("    while i < n:\n        c = seg[i]\n        if c in ' \\t':")
new = r'''    case_stage = case_depth = 0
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

'''
s = s[:a] + new + s[b:]

# ---- newline / ; / && || / ) handling
rep("""        elif c == '\\n':
            finish(len(stack), i)
            at = True
            i += 1""", """        elif c == '\\n':
            finish(len(stack), i)
            at = True
            if not last_op:
                sc = None
            i += 1""")
rep("""            if k > 1 and case_depth > 0:
                expect_pat = True
            at = True
            i += k""", """            if k > 1 and case_depth > 0:
                expect_pat = True
                set_reason('case', None)
            at, sc, last_op = True, None, False
            i += k""")
rep("""            if not in_cond:
                at = True
            i = j""", """            if not in_cond:
                at = True
                op = seg[i:j]
                if op in ('&&', '||'):
                    sc, last_op = op, True
                elif op == '&':
                    sc = None
                else:
                    last_op = True
            i = j""")
rep("""            elif expect_pat:
                expect_pat, at = False, True
            elif stack:""", """            elif expect_pat:
                expect_pat, at = False, True
                set_reason('case', 'case')
            elif stack:""")
# ---- words
rep("""                if w == 'in':
                    expect_pat, case_depth = True, case_depth + 1
            elif expect_pat:
                if w == 'esac':
                    expect_pat, case_depth, at = False, case_depth - 1, False""", """                if w == 'in':
                    expect_pat, case_depth = True, case_depth + 1
                    frame('case')
            elif expect_pat:
                if w == 'esac':
                    expect_pat, at = False, False
                    kw_close('esac')""")
rep("""            elif w in ('for', 'select'):
                at = False
            elif w in _BASH_KEEP:
                pass
            elif w in _BASH_END or w in _BASH_IGN:
                at = False""", """            elif w in ('for', 'select'):
                at = False
                frame('loop')
            elif w in _BASH_KEEP:
                kw_open(w)
            elif w in _BASH_END or w in _BASH_IGN:
                kw_close(w)
                at = False""")
rep("""            else:
                calls.append(Call(w, base + ws, lines(base + ws), kind='cmd'))
                pend.append([len(calls) - 1, i, len(stack)])
                at = False
    finish(0, n)
    return calls""", """            else:
                c = Call(w, base + ws, lines(base + ws), kind='cmd')
                c.cond, c.dead = reasons(), dead is not None
                calls.append(c)
                pend.append([len(calls) - 1, i, len(stack),
                             w in ('exit', 'return', 'break', 'continue', 'exec') and sc is None])
                at, last_op = False, False
    finish(0, n)
    calls.sort(key=lambda c: c.pos)
    return calls""")
rep("import bisect\n", "import bisect\nimport itertools\n")
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
