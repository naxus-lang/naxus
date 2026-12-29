#pragma once
#include "naxus_string.h"
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <sys/stat.h>
#include <unistd.h>

// Shared with existing SDK consumers. Output is always 64 lowercase digits.
static inline void nx_sha256_hex(char out[65], const unsigned char *hash) {
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; ++i) {
        out[2 * i] = hex[hash[i] >> 4];
        out[2 * i + 1] = hex[hash[i] & 15];
    }
    out[2 * CC_SHA256_DIGEST_LENGTH] = 0;
}

static inline int nx_sha256_string(const NaxusString *text, char out[65]) {
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    if (text->len > UINT32_MAX || !CC_SHA256(text->data, (CC_LONG)text->len, digest)) return 0;
    nx_sha256_hex(out, digest);
    return 1;
}

// Consumes fd, including on errors. Never hash a partial read.
static inline int nx_sha256_fd(int fd, char out[65]) {
    if (fd < 0) return 0;
    struct stat st;
    CC_SHA256_CTX ctx;
    unsigned char data[65536], digest[CC_SHA256_DIGEST_LENGTH];
    int ok = !fstat(fd, &st) && S_ISREG(st.st_mode) && CC_SHA256_Init(&ctx);
    while (ok) {
        ssize_t n = read(fd, data, sizeof data);
        if (n < 0 && errno == EINTR) continue;
        if (!n) break;
        ok = n > 0 && CC_SHA256_Update(&ctx, data, (CC_LONG)n);
    }
    if (close(fd) || !ok || !CC_SHA256_Final(digest, &ctx)) return 0;
    nx_sha256_hex(out, digest);
    return 1;
}

static inline int nx_sha256_path(const char *file, char out[65]) {
    return nx_sha256_fd(open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC), out);
}
