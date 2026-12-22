// Exercise the private compiler host independently of the generated IR.
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "../../runtime/naxus_string.h"

static int started, fail_thread, fail_alloc;
static int start(pthread_t *tid, const pthread_attr_t *attr, void *(*work)(void *), void *arg) {
    if (fail_thread) return EAGAIN;
    int result = pthread_create(tid, attr, work, arg);
    if (!result) ++started;
    return result;
}
static void *allocate(size_t size) { return fail_alloc ? NULL : malloc(size); }
#define pthread_create start
#define malloc allocate
#include "../../runtime/naxus_text_batch.h"
#undef malloc
#undef pthread_create

static const NaxusString empty = {"", 0}, comma = {", ", 2}, space = {" ", 1};

static void verify(int workers, int count) {
    started = 0;
    assert(!text_command("open", &comma, &space, 0));
    for (int i = 0; i < count; ++i) {
        char data[] = {(char)i, 0, 'X'};
        NaxusString part = {data, sizeof data};
        assert(!text_command("group", &empty, &empty, 0));
        assert(!text_command("put", &part, &space, 0));
        assert(!text_command("put", &part, &part, 1));
        memset(data, 0, sizeof data);
    }
    assert(text_next(&empty) == &empty);
    assert(text_command("run", &empty, &empty, 0));
    assert(text_command("run", &empty, &empty, 65));
    assert(!text_command("run", &empty, &empty, workers));
    int limit = count < workers ? count : workers;
    assert(started == (fail_thread || !count ? 0 : limit - 1));
    assert(text_command("group", &empty, &empty, 0));
    for (int i = 0; i < count; ++i) {
        const NaxusString *got = text_next(&empty);
        char k = (char)i;
        char expected[] = {k, 0, 'X', ' ', k, 0, 'X', ',', ' ', k, 0, 'X', ' '};
        assert(got->len == sizeof expected && !memcmp(got->data, expected, sizeof expected));
    }
    assert(text_next(&empty) == &empty);
    assert(!text_command("reset", &empty, &empty, 0));
    assert(text_next(&empty) == &empty);
}

int main(void) {
    verify(1, 0);
    verify(1, 513);
    verify(4, 513);
    verify(64, 3);
    verify(64, 513);
    fail_thread = 1;
    verify(4, 513);
    fail_thread = 0;
    assert(!text_command("open", &comma, &space, 0));
    assert(!text_command("group", &empty, &empty, 0));
    fail_alloc = 1;
    assert(text_command("run", &empty, &empty, 1));
    assert(text_next(&empty) == &empty);
    assert(text_command("open", &comma, &space, 0));
    fail_alloc = 0;
    verify(2, 32);
    return 0;
}
