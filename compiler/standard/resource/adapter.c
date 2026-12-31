// Private LP64 bridge to checked Naxus. Only the mutex, a registry root,
// entropy, raw memory and invocation of ABI-supplied callbacks live here.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>

typedef int64_t Word;
typedef struct { _Bool raised; void *object; Word code; int32_t cause; _Bool handled; } Failure;
_Static_assert(sizeof(void *) == sizeof(Word), "LP64");
static Word registry;
static pthread_mutex_t guard = PTHREAD_MUTEX_INITIALIZER;

Word nx_slot_lock(void) {
    pthread_mutex_lock(&guard);
    return (Word)&registry;
}
void nx_slot_unlock(void) { pthread_mutex_unlock(&guard); }
Word nx_slot_token(void) {
    Word token;
    do { arc4random_buf(&token, sizeof token); } while (!token);
    return token;
}
Word nx_slot_alloc(int32_t size) { return (Word)calloc(1, size); }
void nx_slot_free(Word value) { free((void *)value); }
Word nx_slot_read(Word base, int32_t offset) {
    Word value;
    memcpy(&value, (char *)base + offset, sizeof value);
    return value;
}
void nx_slot_write(Word base, int32_t offset, Word value) {
    memcpy((char *)base + offset, &value, sizeof value);
}
Word nx_slot_copy(Word key) { return (Word)strdup((const char *)key); }
int32_t nx_slot_equal(Word a, Word b) { return !strcmp((const char *)a, (const char *)b); }

typedef void *(*Open)(const char *);
typedef void (*Drop)(void *);
Word nx_slot_open(Word acquire, Word key) { return (Word)((Open)acquire)((const char *)key); }
void nx_slot_drop(Word release, Word value) { ((Drop)release)((void *)value); }

#define BIND(ret, name, ...) extern ret impl_##name(void *, __VA_ARGS__, Failure *)
#define CALL(name, ...) impl_##name(NULL, __VA_ARGS__, &(Failure){0})
BIND(Word, create, Word);
BIND(Word, reserve, Word);
BIND(Word, ticket, Word);
BIND(Word, claim, Word);
BIND(Word, take, Word, Word, Word, Word);
BIND(int32_t, store, Word, Word);
BIND(int32_t, accept, Word);
BIND(int32_t, releaseUse, Word);
BIND(int32_t, release, Word);
BIND(int32_t, close, Word);

void *nx_resource_pool(Word capacity) { return (void *)CALL(create, capacity); }
void *nx_resource_reserve(void *pool) { return (void *)CALL(reserve, (Word)pool); }
Word nx_resource_ticket(void *lease) { return CALL(ticket, (Word)lease); }
void *nx_resource_claim(Word ticket) { return (void *)CALL(claim, ticket); }
void *nx_resource_take(void *use, const char *key, Open acquire, Drop drop) {
    return (void *)CALL(take, (Word)use, (Word)key, (Word)acquire, (Word)drop);
}
void nx_resource_store(void *use, void *value) { CALL(store, (Word)use, (Word)value); }
int32_t nx_resource_accept(void *lease) { return CALL(accept, (Word)lease); }
void nx_resource_end_use(void *use) { CALL(releaseUse, (Word)use); }
void nx_resource_release(void *lease) { CALL(release, (Word)lease); }
void nx_resource_close(void *pool) { CALL(close, (Word)pool); }
