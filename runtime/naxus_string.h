#pragma once
#include <stddef.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

int naxus_valid_utf8(const char *data, size_t len);
