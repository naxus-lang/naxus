#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char messages[][2] = {"A", "B"};
static int live_handles;

double probe_double(double x, int scale, double y) {
    return x * scale + y;
}

char *probe_new(int n) {
    if (n < 1 || n > 2) return NULL;
    if (live_handles + 1 != n) abort();
    printf("open %d\n", ++live_handles);
    return messages[n - 1];
}
char *probe_optional(int n) { return probe_new(n); }
void probe_drop(char *h) {
    if (!live_handles || h != messages[live_handles - 1]) abort();
    printf("drop %d\n", live_handles--);
}
const unsigned char *probe_bytes(const char *h, int n) {
    static const unsigned char bytes[] = {'A', 0, 'B', 255};
    return h && n ? bytes : NULL;
}
const char *probe_name(const char *h) { return h; }
const char *probe_bad(const char *h) { return h ? "\xff" : NULL; }
size_t probe_len(const char *s) { return strlen(s); }
unsigned probe_data(const unsigned char *s, int64_t n) {
    return n == 3 && !memcmp(s, "A\0B", 3) ? UINT32_MAX : 0;
}
int64_t probe_wide(int64_t n, uint64_t high, int sentinel) {
    if (high != UINT64_MAX || sentinel != INT32_MIN) abort();
    return n;
}
int probe_ptr(const int64_t *p, void *v) { return !v && (!p || *p == 42); }
int probe_null(const char *s, const unsigned char *b) { return !s && !b; }
int probe_send(const char *const *args, unsigned n, int flags) {
    if (flags != 9) abort();
    if (!args) return n == 0;
    return n == 4 && !strcmp(args[0], "雪") && !args[1] &&
           !strcmp(args[2], "") && !strcmp(args[3], "二");
}
const unsigned *probe_oid(void) {
    static const unsigned oid = 25;
    return &oid;
}
unsigned probe_number(const unsigned *p) { return *p; }
int probe_byte(const unsigned char *p) { return *p; }
