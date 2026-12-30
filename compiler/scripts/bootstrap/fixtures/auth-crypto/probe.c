// Test instrumentation only. Generate unrelated ephemeral pairs in the
// same process, without a file, a passphrase prompt or a command line key.
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <stdio.h>
#include <stdlib.h>

static long live, allocations;
static void *allocate(size_t n, const char *file, int line) {
    void *p = malloc(n);
    if (p) { ++live; ++allocations; }
    return p;
}
static void release(void *p, const char *file, int line) {
    if (p) --live;
    free(p);
}
static void *resize(void *p, size_t n, const char *file, int line) {
    if (!p) return allocate(n, file, line);
    if (!n) { release(p, file, line); return NULL; }
    return realloc(p, n);
}
static void finish(void) {
    OPENSSL_cleanup();
    fprintf(stderr, "OpenSSL live=%ld\n", live);
    if (live || !allocations) abort();
}

int fixture_start(void) {
    if (CRYPTO_set_mem_functions(allocate, resize, release) != 1) return 0;
    if (atexit(finish) != 0) return 0;
    fprintf(stderr, "%s\n", OpenSSL_version(OPENSSL_VERSION));
    return OPENSSL_init_crypto(OPENSSL_INIT_LOAD_CRYPTO_STRINGS, NULL);
}

int fixture_case(void) {
    const char *test = getenv("NX_CRYPTO_CASE");
    return test ? atoi(test) : 0;
}

typedef struct { BIO *secret, *public; } Pair;

void fixture_release(Pair *p) {
    BIO_free(p->secret);
    BIO_free(p->public);
    free(p);
}
Pair *fixture_pair(int bits, int traditional) {
    Pair *p = calloc(1, sizeof(*p));
    if (!p) return NULL;
    EVP_PKEY *key = EVP_PKEY_Q_keygen(NULL, NULL, "RSA", (size_t)bits);
    p->secret = BIO_new(BIO_s_secmem());
    p->public = BIO_new(BIO_s_mem());
    int ok = key && p->secret && p->public &&
        (traditional
         ? PEM_write_bio_PrivateKey_traditional(p->secret, key, NULL, NULL, 0, NULL, NULL)
         : PEM_write_bio_PrivateKey(p->secret, key, NULL, NULL, 0, NULL, NULL)) == 1 &&
        PEM_write_bio_PUBKEY(p->public, key) == 1 &&
        BIO_write(p->secret, "", 1) == 1 && BIO_write(p->public, "", 1) == 1;
    EVP_PKEY_free(key);
    if (!ok) { fixture_release(p); return NULL; }
    return p;
}
const char *fixture_private(Pair *p) {
    char *s = NULL;
    BIO_get_mem_data(p->secret, &s);
    return s;
}
const char *fixture_public(Pair *p) {
    char *s = NULL;
    BIO_get_mem_data(p->public, &s);
    return s;
}
