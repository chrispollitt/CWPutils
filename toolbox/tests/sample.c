#include <stdio.h>
#include <stdlib.h>
#define X(a) foo(a)

static int fib(int n) { return n < 2 ? n : fib(n-1) + fib(n-2); }
static void run(const char *cmd) {
    printf("running %s\n", cmd);
    system(cmd);
    system("ls -l /tmp");
}
int main(int argc, char **argv) {
    char *s = "not_a_call(x) { }";
    run("date");
    printf("%d\n", fib(10));
    FILE *p = popen("uname -a", "r");
    execlp("ls", "ls", "-l", (char*)NULL);
    return 0;
}
