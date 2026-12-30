// Only linked into the failure test. Returning a partial buffer is never
// sufficient, even when the caller asks for just one byte.
#include <openssl/rand.h>
#include <stdio.h>
#include <string.h>
extern int fixture_case(void);
int RAND_bytes(unsigned char *data, int n) {
    if (n > 0) memset(data, 0xa5, (size_t)n);
    fputs("failure injected\n", stderr);
    return fixture_case() == 1 ? 0 : -1;
}
