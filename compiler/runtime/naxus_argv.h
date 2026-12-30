#pragma once
#include "naxus_file_kind.h"
enum { MAX_ARGS = 256 };
static int unpack(char **argv, const NaxusString *data, char *buffer) {
    size_t len = data->len;
    if (!len || len >= 65536 || data->data[len-1]) return 0;
    memcpy(buffer, data->data, len);
    int n = 0;
    for (size_t pos = 0; pos < len;) {
        if (n == MAX_ARGS) return 0;
        argv[n++] = buffer + pos;
        size_t size = strlen(buffer + pos);
        if (size >= PATH_MAX) return 0;
        pos += size + 1;
    }
    argv[n] = NULL;
    return n && argv[0][0] == '/';
}
