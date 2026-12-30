#include "naxus_string.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A bounded buffer of printable 60-bit words. The caller owns the record
// layout and copies the borrowed result before the next pack operation.
static _Thread_local char *buffer_words;
static _Thread_local size_t buffer_used, buffer_capacity;
__attribute__((destructor)) static void buffer_words_close(void) { free(buffer_words); }

static int buffer_reserve(size_t size) {
    const size_t limit = 64u << 20;
    if (size > limit - buffer_used) return 0;
    size_t capacity = buffer_capacity ? buffer_capacity : 4096;
    while (capacity < buffer_used + size) capacity *= 2;
    if (capacity != buffer_capacity) {
        char *grown = realloc(buffer_words, capacity + 1);
        if (!grown) return 0;
        buffer_words = grown;
        buffer_capacity = capacity;
    }
    return 1;
}

int64_t nx_sys_words_write(int64_t value, int64_t first) {
    if (first < 32 || first > 63) return 1;
    if ((uint64_t)value >> 60) return 1;
    if (buffer_used + 10 > buffer_capacity && !buffer_reserve(10)) return 1;
    for (unsigned j = 0; j < 10; ++j) {
        buffer_words[buffer_used++] = (char)(first + (value & 63));
        value >>= 6;
    }
    return 0;
}

int64_t nx_sys_words_read(const NaxusString *data, int64_t offset, int64_t first) {
    if (first < 32 || first > 63) return -1;
    if (offset < 0 || data->len < 10 || (uint64_t)offset > data->len - 10) return -1;
    uint64_t value = 0;
    for (unsigned j = 0; j < 10; ++j) {
        unsigned digit = (unsigned char)data->data[offset + j] - (unsigned)first;
        if (digit > 63) return -1;
        value |= (uint64_t)digit << (6 * j);
    }
    return (int64_t)value;
}

int64_t nx_sys_words_append(const NaxusString *text) {
    if (!buffer_reserve(text->len)) return 1;
    if (text->len) memcpy(buffer_words + buffer_used, text->data, text->len);
    buffer_used += text->len;
    return 0;
}

int64_t nx_sys_words_clear(void) {
    buffer_used = 0;
    return 0;
}

const NaxusString *nx_sys_words_take(void) {
    static const NaxusString empty = {"", 0};
    static _Thread_local NaxusString result;
    if (!buffer_used) return &empty;
    buffer_words[buffer_used] = 0;
    result = (NaxusString){buffer_words, buffer_used};
    buffer_used = 0;
    return &result;
}
