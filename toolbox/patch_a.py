s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:80])
    s = s.replace(a, b)

rep("""    ctor: bool = False              # `new Name`
""", """    ctor: bool = False              # `new Name`
    cond: tuple = ()                # why the call only sometimes runs: ('loop', 'if') ...
    dead: bool = False              # can never run (after exit/return, if (0) ...)
""")

start = s.index("def _py_collect(body, imports, prog):")
end = s.index("def extract_python(prog, path, text):")
new = r'''_PY_EXIT = {'sys.exit', 'exit', 'quit', 'os._exit', 'os.abort'}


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
            block(s.orelse, cond + ['else'], dead or k is True or guard and False)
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


'''
s = s[:start] + new + s[end:]
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
