#pragma once
#include <stddef.h>

// Private SDK contract. The caller owns the buffers. Check a canonical
// 24-byte encoding of 16 bytes, or encode a digest with a trailing NUL.
// Both operations return 1 on success and 0 on failure.
int nx_base64_valid_16(const char encoded[24]);
int nx_sha1_base64(const void *data, size_t length, char encoded[29]);
