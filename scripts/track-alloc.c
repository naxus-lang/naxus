#undef malloc
#undef free
#include <stdio.h>
int live;
void *tracked_malloc(size_t n) { return count(malloc(n)); }
void tracked_free(void *p) { if (p) --live; free(p); }
__attribute__((destructor)) static void check(void) { fprintf(stderr, "live=%d\n", live); }
