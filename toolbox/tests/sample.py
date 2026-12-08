import os, subprocess, sys
from subprocess import run as sh

class Greeter:
    def __init__(self, name):
        self.name = name
        self.log("init")

    def log(self, msg):
        print(msg)

    def greet(self):
        self.log("hi " + self.name)
        return len(self.name)

def fact(n):
    return 1 if n < 2 else n * fact(n - 1)

def helper(path):
    os.system("ls -l " + path)
    out = subprocess.check_output(["git", "status", "-s"])
    sh("echo done", shell=True)
    return out

def main():
    g = Greeter("bob")
    g.greet()
    print(fact(5))
    helper(sys.argv[1])
    os.path.join("a", "b")

if __name__ == "__main__":
    main()
