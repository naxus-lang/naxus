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