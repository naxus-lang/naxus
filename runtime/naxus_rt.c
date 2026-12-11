#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

NaxusString *naxus_string_from_cstr(const char *s) {
    NaxusString *out = (NaxusString *)malloc(sizeof(NaxusString));
    if (out == NULL) {
        return NULL;
    }
    if (s == NULL) {
        out->data = "";
        out->len = 0;
        return out;
    }
    size_t len = strlen(s);
    char *buf = (char *)malloc(len + 1);
    if (buf == NULL) {
        free(out);
        return NULL;
    }
    memcpy(buf, s, len + 1);
    out->data = buf;
    out->len = len;
    return out;
}

NaxusString *naxus_string_dup(const NaxusString *s) {
    NaxusString *out = (NaxusString *)malloc(sizeof(NaxusString));
    if (out == NULL) {
        return NULL;
    }
    if (s == NULL) {
        return NULL;
    }
    if (s->data == NULL || s->len == 0) {
        out->data = "";
        out->len = 0;
        return out;
    }
    char *buf = (char *)malloc(s->len + 1);
    if (buf == NULL) {
        free(out);
        return NULL;
    }
    memcpy(buf, s->data, s->len);
    buf[s->len] = '\0';
    out->data = buf;
    out->len = s->len;
    return out;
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