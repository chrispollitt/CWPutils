s = open('calltree.py', encoding='utf-8').read()
def rep(a, b):
    global s
    assert s.count(a) == 1, (s.count(a), a[:90])
    s = s.replace(a, b)
rep("""def _operand_end(seg, i, stop_comma):""", """def _operand_end(seg, i, stop_comma, nl=False):""")
rep("""        elif d == 0 and (c == ';' or (stop_comma and c == ',')):
            return i""", """        elif d == 0 and (c == ';' or (stop_comma and c == ',') or (nl and c == '\n')):
            return i""")
rep("""_operand_end(seg, m.end(), op not in ('and', 'or')), _SC_NAME[op]))""",
    """_operand_end(seg, m.end(), op not in ('and', 'or'), ps), _SC_NAME[op]))""")
rep("""        elif lang == 'perl' and kw in ('for', 'foreach'):
            pm = re.compile(r'[^({;]*\(').match(seg, j)""", """        elif ps and kw == 'catch':                  # catch [Type] { ... }
            hdr = seg.find('{', j)
            if hdr < 0:
                continue
        elif lang == 'perl' and kw in ('for', 'foreach'):
            pm = re.compile(r'[^({;]*\(').match(seg, j)""")
open('calltree.py', 'w', encoding='utf-8', newline='\n').write(s)
