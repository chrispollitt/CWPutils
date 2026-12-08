s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:90])
    s = s.replace(a, b)

rep("""    __slots__ = ('kind', 'text', 'loc', 'count', 'kids', 'trunc', 'via')

    def __init__(self, kind, text, loc='', count=1, kids=None, trunc=False, via=None):
        self.kind, self.text, self.loc, self.count = kind, text, loc, count
        self.kids, self.trunc, self.via = kids if kids is not None else [], trunc, via""",
"""    __slots__ = ('kind', 'text', 'loc', 'count', 'kids', 'trunc', 'via', 'cond', 'dead')

    def __init__(self, kind, text, loc='', count=1, kids=None, trunc=False, via=None,
                 cond=(), dead=False):
        self.kind, self.text, self.loc, self.count = kind, text, loc, count
        self.kids, self.trunc, self.via = kids if kids is not None else [], trunc, via
        self.cond, self.dead = cond, dead""")

rep("""        key = (k.kind, k.text, k.via)
        if key in seen:""", """        key = (k.kind, k.text, k.via, k.cond, k.dead)
        if key in seen:""")

rep("""        if cat == 'func':
            key = ('f', id(t))
        elif cat == 'script':
            key = ('x', id(t[0]), t[1])
        elif cat == 'sys':
            key = ('s', sys_text(c), c.via)
        else:
            key = ('l', c.full or c.name)""", """        flags = (c.cond, c.dead)
        if cat == 'func':
            key = ('f', id(t), flags)
        elif cat == 'script':
            key = ('x', id(t[0]), t[1], flags)
        elif cat == 'sys':
            key = ('s', sys_text(c), c.via, flags)
        else:
            key = ('l', c.full or c.name, flags)""")

rep("""                kids.append(Node('sys', sys_text(c), count=n, via=c.via))""",
    """                kids.append(Node('sys', sys_text(c), count=n, via=c.via, cond=c.cond, dead=c.dead))""")
rep("""                kids.append(Node('lib', c.full or c.name, count=n))""",
    """                kids.append(Node('lib', c.full or c.name, count=n, cond=c.cond, dead=c.dead))""")
rep("""                kids.append(Node('rec', text, '', n))
                continue""", """                kids.append(Node('rec', text, '', n, cond=c.cond, dead=c.dead))
                continue""")
rep("""            sub.kind, sub.text, sub.loc, sub.via, sub.count = 'script', text, '', top.lang, n
            kids.append(sub)""", """            sub.kind, sub.text, sub.loc, sub.via, sub.count = 'script', text, '', top.lang, n
            sub.cond, sub.dead = c.cond, c.dead
            kids.append(sub)""")
rep("""                kids.append(Node('rec', t.qname, t.loc, n))
        elif o.show_func:
            sub = build(prog, t, depth + 1, path | {t}, o)
            sub.count = n
            kids.append(sub)
        else:                       # functions hidden: show what they call, in place
            kids.extend(build(prog, t, depth, path | {t}, o).kids)""", """                kids.append(Node('rec', t.qname, t.loc, n, cond=c.cond, dead=c.dead))
        elif o.show_func:
            sub = build(prog, t, depth + 1, path | {t}, o)
            sub.count, sub.cond, sub.dead = n, c.cond, c.dead
            kids.append(sub)
        else:                       # functions hidden: show what they call, in place,
            for k in build(prog, t, depth, path | {t}, o).kids:     # under the call site's flags
                k.cond, k.dead = c.cond + k.cond, k.dead or c.dead
                kids.append(k)""")

# roots: functions nobody calls are not roots any more
rep("""            mains = [f for f in fs if f.name == 'main']
            roots += mains or free(fs)""", """            roots += [f for f in fs if f.name == 'main']""")
rep("""                    roots.append(top[0])
            else:
                roots += free(fs)""", """                    roots.append(top[0])""")

rep("COL_FUNC, COL_LIB, COL_SYS, COL_REC, COL_ROOT, COL_DIM = '1;32', '36', '1;31', '33', '1;4', '2'",
    "COL_FUNC, COL_LIB, COL_SYS, COL_REC, COL_ROOT, COL_DIM = '1;32', '36', '1;31', '33', '1;4', '2'\nCOL_COND, COL_DEAD = '33', '1;35'")
rep("""    if n.count > 1:
        s += st(COL_DIM, ' x%d' % n.count if st.ascii else ' ×%d' % n.count)
    return s""", """    if n.dead:
        s += st(COL_DEAD, ' [UNREACHABLE]')
    if n.cond:
        s += st(COL_COND, ' [? ' + ' > '.join(n.cond) + ']')
    if n.count > 1:
        s += st(COL_DIM, ' x%d' % n.count if st.ascii else ' ×%d' % n.count)
    return s""")
rep("""        '  ' + st(COL_DIM, 'x3') + '                 identical""", """        '  ' + st(COL_COND, '[? if]') + '            only sometimes runs: if / else / elif / case / loop / && / || / ?: / and / or / except / trap / #ifdef',
        '  ' + st(COL_DEAD, '[UNREACHABLE]') + '    can never run: after exit / return / die / break, if (0), #if 0',
        '  ' + st(COL_DIM, 'x3') + '                 identical""")
rep("help='also show never-called functions as extra roots')", "help='also show functions that nobody calls, each as an extra root')")
rep("""    if not roots:
        warn('nothing to show')
        return 1""", """    if not roots:
        warn('nothing to show: no top-level calls or main() - name a function with -e FUNC, '
             'or use --all to list functions that nobody calls')
        return 1""")
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
