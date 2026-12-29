#include <stdio.h>
#include "naxus_string.h"

void naxus_report_error(int code) {
#ifdef NX_ASYNC_EVENTS
    if (code < 0) {
        const char *cause = code == -11 ? "TimeoutError" :
                            code == -12 ? "AbortError" :
                            code == -5 ? "OutOfMemoryError" : "AsyncIoError";
        fprintf(stderr, "naxus: %s\n", cause);
        return;
    }
#endif
    const char *cause = code == 10 ? "CIntegerRangeError" :
                        code == 9 ? "InvalidCStringError" :
                        code == 8 ? "AllocationSizeError" :
                        code == 6 ? "PoolCapacityError" :
                        code == 7 ? "InvalidHandleError" :
                        code == 5 ? "OutOfMemoryError" :
                        code == 1 ? "before failed" :
                        code == 2 ? "after failed" :
                        code == 3 ? "lifecycle open failed" : "unhandled error";
    fprintf(stderr, "naxus: %s\n", cause);
}

// Codes from 11 identify user exceptions. Negative reports belong to async I/O.
void naxus_report_type_error(void) {
    fputs("naxus: TypeError\n", stderr);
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

void naxus_console_log_many(int n, double *xs) {
    for (int i = 0; i < n; i++) {
        if (i > 0) {
            printf(" ");
        }
        printf("%g", xs[i]);
    }
    printf("\n");
}
