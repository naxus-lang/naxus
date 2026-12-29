#include "naxus_iconv.h"

int64_t nx_codec_cp932(int64_t encode, const char *data, int64_t size, char *out, int64_t capacity) {
    return nx_iconv("CP932", encode, data, size, out, capacity);
}
