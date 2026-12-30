#pragma once
#include "naxus_string.h"
#include "naxus_memory.h"
#include <assert.h>
#include <stdio.h>

typedef NaxusString Text;
typedef struct { double x, y; } Pair;
extern void *naxus_map_new(void);
extern void *naxus_map_in(NxRegion *, void (*)(void *));
extern void *naxus_map_new_with_drop(void (*)(void *));
extern void *naxus_map_clone(void *, void *(*)(void *));
extern void naxus_map_free(void *);
extern long long naxus_map_size(void *);
extern int naxus_map_has(void *, const Text *);
extern double naxus_map_set_string(void *, const Text *, const Text *);
extern const Text *naxus_map_get_string(void *, const Text *);
extern char *naxus_map_take_string(void *, const Text *, unsigned long *);
extern void *naxus_map_set_ptr(void *, const Text *, void *);
extern void *naxus_map_get_ptr(void *, const Text *);
extern void *naxus_map_take_ptr(void *, const Text *);
extern double naxus_map_set_point(void *, const Text *, const Pair *);
extern double naxus_map_get_point_into(void *, const Text *, Pair *);
extern long long naxus_map_get_int(void *, const Text *);
#define SCALAR(name, type) \
    extern double naxus_map_set_##name(void *, const Text *, type); \
    extern int naxus_map_try_get_##name(void *, const Text *, type *); \
    extern int naxus_map_take_##name(void *, const Text *, type *)
SCALAR(int, long long);
SCALAR(f64, double);
SCALAR(bool, char);
