#pragma once
#include <stdlib.h>
#include <string.h>
extern int live;
void *tracked_malloc(size_t n);
void *tracked_calloc(size_t n, size_t width);
void *tracked_aligned_alloc(size_t align, size_t n);
void *tracked_realloc(void *p, size_t n);
void tracked_free(void *p);
#define aligned_alloc(a,n) tracked_aligned_alloc(a,n)
#define malloc(n) tracked_malloc(n)
#define calloc(n,s) tracked_calloc(n,s)
#define realloc(p,n) tracked_realloc(p,n)
#define free(p) tracked_free(p)
