#pragma once
#ifndef __ASSEMBLER__
#include <stdlib.h>
#include <string.h>
#ifdef NX_TRACK_THREADS
#ifdef NX_ALLOC_PROFILE
#error The allocation size table is single-threaded
#endif
typedef _Atomic int LiveCounter;
#else
typedef int LiveCounter;
#endif
extern LiveCounter live;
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
#endif
