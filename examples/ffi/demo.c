#include <stdlib.h>
#include <string.h>
typedef struct { int x, y; } Pair;
Pair demo_add(Pair p) { p.x += p.y; return p; }
void demo_move(Pair *p) { p->y++; }
int demo_sum(const Pair *p) { return p->x + p->y; }
static int drops;
char *demo_new(const char *s) { return strdup(s); }
void demo_free(char *s) { if (!s) abort(); free(s); ++drops; }
const char *demo_text(const char *s) { return s; }
int demo_count(void) { return drops; }
int demo_argv(int n, const char *const *args) {
    return n == 3 && !strcmp(args[0], "one") && !args[1] && !strcmp(args[2], "");
}
