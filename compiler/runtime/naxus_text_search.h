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
    while (j < needle->len) {
        if (off == s->len || nx_text_next_scalar(s, &off) != nx_text_next_scalar(needle, &j)) return 0;
    }
    return 1;
}
