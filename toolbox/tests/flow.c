#include <stdio.h>
#include <stdlib.h>
static void a(void){}
static void b(void){}
static void c(void){}
static void unused(void){ a(); }
int main(int argc, char **argv) {
    a();
    if (argc > 1) { b(); } else c();
    for (int i = 0; i < 3; i++) printf("x");
    argc && system("ls");
#if 0
    system("never");
#endif
#ifdef DEBUG
    printf("dbg");
#endif
    switch (argc) { case 1: a(); break; default: b(); }
    return 0;
    c();
}
