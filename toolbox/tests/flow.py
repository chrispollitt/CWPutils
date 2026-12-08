import os, sys
def a(): pass
def b(): pass
def c(): pass
def d(): pass
def e(): pass
def never(): pass
def f(x):
    a()
    if x:
        b()
    else:
        c()
    for i in x:
        d()
    y = e() if x else None
    x and a()
    try:
        os.system("true")
    except Exception:
        os.system("false")
    return 1
    os.system("never")
def main():
    f(1)
    sys.exit(0)
    a()
def unused(): never()
if __name__ == "__main__":
    main()
