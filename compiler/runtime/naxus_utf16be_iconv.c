#include "naxus_iconv.h"

int64_t nx_codec_utf16be(int64_t encode, const char *data, int64_t size, char *out, int64_t capacity) {
    return nx_iconv("UTF-16BE", encode, data, size, out, capacity);
}
