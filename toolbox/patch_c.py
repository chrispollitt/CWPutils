s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:80])
    s = s.replace(a, b)

rep("def c_calls(orig, m, lo, hi, lines):", "def c_calls(orig, m, lo, hi, lines, ppc=()):")
rep("""        calls.append(Call(name, s, lines(s)))
    return calls
""", """        calls.append(Call(name, s, lines(s)))
    conds = [(a - lo, b - lo, r) for a, b, r in ppc if r]
    deads = [(a - lo, b - lo) for a, b, r in ppc if r is None]
    annotate([(c.pos - lo, c) for c in calls], m[lo:hi], 'c', conds, deads)
    return calls
""")
rep("""    m, lines, stem = mask_c(text), Lines(text), module_stem(path)
    for name, npos, lo, hi in c_functions(m):
        f = Func(name, path, lines(npos), 'c', module=stem)
        f.calls = c_calls(text, m, lo + 1, hi, lines)""", """    m, lines, stem = mask_c(text), Lines(text), module_stem(path)
    ppc = c_preproc(text)
    for name, npos, lo, hi in c_functions(m):
        f = Func(name, path, lines(npos), 'c', module=stem)
        f.calls = c_calls(text, m, lo + 1, hi, lines, ppc)""")
rep("""        return out

    for name, npos, o, c in funcs:
        cls = None""", """        annotate([(c.pos - lo, c) for c in out], seg, 'php')
        return out

    for name, npos, o, c in funcs:
        cls = None""")
rep("""        return out

    def pkg_at(off):""", """        annotate([(c.pos - lo, c) for c in out], seg, 'perl')
        return out

    def pkg_at(off):""")
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
