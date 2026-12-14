// Test-only counters, scoped to one invocation of the compiled example.
static unsigned long char_at, scanned, copied, concats, concat_bytes;
#define NX_STRING_COUNT(field, amount) (field += (amount))
#include "../runtime/naxus_rt.c"

__attribute__((destructor)) static void report(void) {
    fprintf(stderr, "%lu %lu %lu %lu %lu\n", char_at, concats, concat_bytes,
            scanned, copied + concat_bytes);
}
