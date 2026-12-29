#pragma once
#include "naxus_text.h"
#include <errno.h>
#include <iconv.h>

// Stateless records only. A single call with a bounded destination preserves
// the substitution count, including on systems that transliterate by default.
static inline int64_t nx_iconv(const char *name, int64_t encode, const char *data,
                               int64_t size, char *out, int64_t capacity) {
    if (size < 0 || capacity < 0) return -1;
    if (!size) return 0;
    iconv_t cd = iconv_open(encode ? name : "UTF-8", encode ? "UTF-8" : name);
    if (cd == (iconv_t)-1) return -1 - errno;
#ifdef ICONV_SET_ILSEQ_INVALID
    int strict = 1;
    iconvctl(cd, ICONV_SET_ILSEQ_INVALID, &strict);
#endif
    char *input = (char *)data;
    size_t len = (size_t)size, available = (size_t)capacity;
    size_t result = iconv(cd, &input, &len, &out, &available);
    int code = errno;
    iconv_close(cd);
    if (result == (size_t)-1) return -1 - code;
    if (result || len) return -1;
    return capacity - (int64_t)available;
}
