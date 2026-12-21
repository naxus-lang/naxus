// Two threads make their first write concurrently. Neither thread may see
// the other's observer or task, even when their slots are cleared separately.
#include "naxus_thread_slot.h"
#include <assert.h>
#include <pthread.h>
#include <stddef.h>

NX_THREAD_SLOT task;
NX_THREAD_SLOT observer;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t condition = PTHREAD_COND_INITIALIZER;
static int ready;

static void *worker(void *id) {
    assert(nx_slot_get(&task) == NULL && nx_slot_get(&observer) == NULL);
    nx_slot_set(&task, id);
    nx_slot_set(&observer, &id);
    assert(pthread_mutex_lock(&mutex) == 0);
    ++ready;
    assert(pthread_cond_broadcast(&condition) == 0);
    while (ready < 2) assert(pthread_cond_wait(&condition, &mutex) == 0);
    assert(pthread_mutex_unlock(&mutex) == 0);
    assert(nx_slot_get(&task) == id);
    nx_slot_set(&task, NULL);
    assert(nx_slot_get(&observer) == &id);
    nx_slot_set(&observer, NULL);
    return NULL;
}

int main(void) {
    pthread_t threads[2];
    for (int i = 0; i < 2; ++i)
        assert(pthread_create(&threads[i], NULL, worker, &threads[i]) == 0);
    for (int i = 0; i < 2; ++i)
        assert(pthread_join(threads[i], NULL) == 0);
    assert(nx_slot_get(&task) == NULL && nx_slot_get(&observer) == NULL);
    return 0;
}
