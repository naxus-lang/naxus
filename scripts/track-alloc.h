#include <stdlib.h>
#include <string.h>
extern int live;
static inline void *count(void *p) { if (p) ++live; return p; }
static inline void *resize(void *p, size_t n) { return p ? realloc(p, n) : count(malloc(n)); }
void *tracked_malloc(size_t n);
void tracked_free(void *p);
#define aligned_alloc(a,n) count(aligned_alloc(a,n))
#define malloc(n) tracked_malloc(n)
#define calloc(n,s) count(calloc(n,s))
#define realloc(p,n) resize(p,n)
#define free(p) tracked_free(p)
