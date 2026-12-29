// Private byte codec ABI. No path, file descriptor, allocation or global state.
// The caller supplies room for four output bytes per input byte. Return the
// byte count, or -(errno + 1) for an invalid or non-reversible conversion.
#pragma once
#include "naxus_string.h"
#include <stdint.h>
#include <string.h>

typedef int64_t NxTranscode(int64_t encode, const char *input, int64_t size,
                            char *output, int64_t capacity);
extern NxTranscode nx_codec_utf16le, nx_codec_utf16be, nx_codec_cp932;

enum { UTF8, UTF16LE, UTF16BE, CP932 };

static inline int nx_text_skip_bom(int encoding, const char *data, size_t n) {
    if (encoding == UTF8) return n >= 3 && !memcmp(data, "\xef\xbb\xbf", 3) ? 3 : 0;
    if ((encoding == UTF16LE || encoding == UTF16BE) && n >= 2) {
        const char *bom = encoding == UTF16LE ? "\xff\xfe" : "\xfe\xff";
        if (!memcmp(data, bom, 2)) return 2;
        if (data[0] == bom[1] && data[1] == bom[0]) return -1;
    }
    return 0;
}

// UTF-16 delimiters match only on code-unit boundaries. A short read may
// leave the first byte in the preceding buffer.
static inline size_t nx_text_line(int encoding, const char *previous, size_t used,
                                  const unsigned char *src, size_t n) {
    if (encoding == UTF16LE || encoding == UTF16BE) {
        for (size_t i = (used & 1) ? 0 : 1; i < n; i += 2) {
            unsigned a = i ? src[i - 1] : (unsigned char)previous[used - 1];
            unsigned unit = encoding == UTF16LE ? a + 256u * src[i] : 256u * a + src[i];
            if (unit == 10) return i + 1;
        }
        return 0;
    }
    const unsigned char *lf = memchr(src, '\n', n);
    return lf ? (size_t)(lf - src) + 1 : 0;
}
