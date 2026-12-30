#pragma once
#include "naxus_string.h"

// Shared scalar iterator. The prefix and indexOf clients may be in
// different archive members. Neither one owns the input buffer.
__attribute__((visibility("hidden")))
unsigned nx_text_next_scalar(const NaxusString *, size_t *);

// The core supplies one external definition when this is not inlined.
__attribute__((visibility("hidden")))
inline int nx_text_matches_at(const NaxusString *s, size_t off, const NaxusString *needle) {
    size_t j = 0;
    // Across archive members the optimizer cannot see that the iterator
    // leaves both lengths unchanged. Keep them in registers in optimized
    // builds and avoid two additional stack slots in unoptimized builds.
#ifdef __OPTIMIZE__
    const size_t s_len = s->len, needle_len = needle->len;
#define NX_MATCH_LEN(input) input##_len
#else
#define NX_MATCH_LEN(input) ((input)->len)
#endif
    while (j < NX_MATCH_LEN(needle)) {
        if (off == NX_MATCH_LEN(s) || nx_text_next_scalar(s, &off) != nx_text_next_scalar(needle, &j)) return 0;
    }
#undef NX_MATCH_LEN
    return 1;
}
