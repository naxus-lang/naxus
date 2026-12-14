#include <stdio.h>

void naxus_report_error(int code) {
    const char *cause = code == 1 ? "before failed" :
                        code == 2 ? "after failed" :
                        code == 3 ? "lifecycle open failed" : "unhandled error";
    fprintf(stderr, "naxus: %s\n", cause);
}
#include <stdlib.h>
#include <string.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

// Owned strings have one allocation, including the empty string. Literal and
// borrowed views have the same ABI but are never passed to naxus_string_free.
static NaxusString *copy_string(const char *data, size_t len) {
    if (len > (size_t)-1 - sizeof(NaxusString) - 1) return NULL;
    NaxusString *out = malloc(sizeof(*out) + len + 1);
    if (out == NULL) return NULL;
    char *buf = (char *)(out + 1);
    if (len != 0) memcpy(buf, data, len);
    buf[len] = '\0';
    out->data = buf;
    out->len = len;
    return out;
}

NaxusString *naxus_string_from_cstr(const char *s) {
    return copy_string(s, s ? strlen(s) : 0);
}

// Copies a malloc'd C string into one Naxus string, then frees the source.
// The compiler does not infer this from an extern return type.
NaxusString *naxus_string_from_owned_cstr(char *s) {
    if (s == NULL) return NULL;
    NaxusString *out = naxus_string_from_cstr(s);
    free(s);
    return out;
}

NaxusString *naxus_string_dup(const NaxusString *s) {
    if (s == NULL) return NULL;
    return copy_string(s->data, s->data ? s->len : 0);
}

void naxus_string_free(NaxusString *s) {
    free(s);
}

void naxus_print_string(const NaxusString *s) {
    if (s == NULL || s->data == NULL) {
        putchar('\n');
        return;
    }
    fwrite(s->data, 1, s->len, stdout);
    putchar('\n');
}

void naxus_console_log_u64(unsigned long long x) {
    printf("%llu\n", x);
}

void naxus_console_log(double x) {
    printf("%g\n", x);
}

void naxus_console_log_int(long long x) {
    printf("%lld\n", x);
}

void naxus_console_log_string(const NaxusString *s) {
    if (s == NULL || s->data == NULL) {
        putchar('\n');
        return;
    }
    fwrite(s->data, 1, s->len, stdout);
    putchar('\n');
}

double naxus_string_eq(const NaxusString *a, const NaxusString *b) {
    if (a == NULL || b == NULL) {
        return 0.0;
    }
  if (a->len != b->len) {
        return 0.0;
    }
    if (a->len == 0) {
        return 1.0;
    }
    if (a->data == NULL || b->data == NULL) {
        return 0.0;
    }
    return memcmp(a->data, b->data, a->len) == 0 ? 1.0 : 0.0;
}

void naxus_console_log_many(int n, double *xs) {
    for (int i = 0; i < n; i++) {
        if (i > 0) {
            printf(" ");
        }
        printf("%g", xs[i]);
    }
    printf("\n");
}
// Three words of caller storage: cached length + 1, scalar index, byte offset.
// Invalid input consumes one byte and yields the replacement character.
static size_t scalar_width(const unsigned char *s, size_t n) {
    if (!n || s[0] < 0x80) return 1;
    if (s[0] < 0xc2 || s[0] > 0xf4) return 0;
    size_t w = s[0] < 0xe0 ? 2 : s[0] < 0xf0 ? 3 : 4;
    if (n < w) return 0;
    for (size_t i = 1; i < w; i++) if ((s[i] & 0xc0) != 0x80) return 0;
    if ((s[0] == 0xe0 && s[1] < 0xa0) || (s[0] == 0xed && s[1] >= 0xa0) ||
        (s[0] == 0xf0 && s[1] < 0x90) || (s[0] == 0xf4 && s[1] >= 0x90)) return 0;
    return w;
}

long long naxus_string_bytes(const NaxusString *s) {
    return s ? (long long)s->len : 0;
}

long long naxus_string_length(const NaxusString *s, size_t *cursor) {
    if (!s) return 0;
    if (cursor && cursor[0]) return (long long)(cursor[0] - 1);
    size_t count = 0;
    for (size_t i = 0; i < s->len; count++) {
        size_t w = scalar_width((const unsigned char *)s->data + i, s->len - i);
        i += w ? w : 1;
    }
    if (cursor) cursor[0] = count + 1;
    return (long long)count;
}

NaxusString *naxus_string_char_at(const NaxusString *s, long long index, size_t *cursor) {
    if (!s || index < 0 || (size_t)index >= s->len) return copy_string("", 0);
    size_t pos = 0, offset = 0;
    if (cursor && cursor[1] <= (size_t)index) {
        pos = cursor[1];
        offset = cursor[2];
    }
    while (offset < s->len) {
        const char *p = s->data + offset;
        size_t w = scalar_width((const unsigned char *)p, s->len - offset);
        if (pos == (size_t)index) {
            if (cursor) { cursor[1] = pos; cursor[2] = offset; }
            return w ? copy_string(p, w) : copy_string("\xef\xbf\xbd", 3);
        }
        offset += w ? w : 1;
        pos++;
    }
    return copy_string("", 0);
}

NaxusString *naxus_string_concat(const NaxusString *a, const NaxusString *b) {
    size_t n = a ? a->len : 0, m = b ? b->len : 0;
    if (n > (size_t)-1 - m || n + m > (size_t)-1 - sizeof(NaxusString) - 1) abort();
    NaxusString *out = malloc(sizeof(*out) + n + m + 1);
    if (!out) abort();
    char *buf = (char *)(out + 1);
    if (n) memcpy(buf, a->data, n);
    if (m) memcpy(buf + n, b->data, m);
    buf[n + m] = 0;
    out->data = buf;
    out->len = n + m;
    return out;
}

#include "naxus_decimal.h"
