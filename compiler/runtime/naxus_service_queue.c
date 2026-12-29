#include "naxus_application.h"
#include "naxus_web.h"

// Bounded scalar bridge for a synchronous subject and one stream reader.
typedef struct Queue {
    struct Queue *previous;
    size_t capacity, first, count;
    int closed;
    Word data[];
} Queue;

// A disconnect unwinds the entire request. Detach before releasing any
// borrowed storage. Completion alone must still allow draining pending data.
static void unsubscribe(void *ptr) {
    for (Queue *q = ptr; q; q = q->previous) {
        q->closed = 1;
        q->count = 0;
    }
}
Word nx_app_buffer(Context *c, Word capacity) {
    if (!capacity || capacity > (SIZE_MAX - sizeof(Queue)) / sizeof(Word)) nx_app_abort(c);
    Queue *q = nx_app_alloc(c, sizeof *q + capacity * sizeof(Word));
    q->capacity = capacity;
    q->previous = c->subscriptions;
    c->subscriptions = q;
    c->unsubscribe = unsubscribe;
    return (Word)q;
}
Word nx_app_enqueue(Context *c, Word handle, Word value) {
    Queue *q = (Queue *)handle;
    if (!q || q->closed || nx_web_cancelled()) nx_app_abort(c);
    if (q->count == q->capacity) {
        q->first = (q->first + 1) % q->capacity;
        q->count--;
    }
    q->data[(q->first + q->count++) % q->capacity] = value;
    return 0;
}
Word nx_app_complete(Context *c, Word handle) {
    (void)c;
    ((Queue *)handle)->closed = 1;
    return 0;
}
Word nx_app_pending(Context *c, Word handle) {
    Queue *q = (Queue *)handle;
    if (!q || !q->closed || nx_web_cancelled()) nx_app_abort(c);
    return q->count != 0;
}
Word nx_app_shift(Context *c, Word handle) {
    Queue *q = (Queue *)handle;
    if (!q || !q->count || nx_web_cancelled()) nx_app_abort(c);
    Word n = q->data[q->first];
    q->first = (q->first + 1) % q->capacity;
    q->count--;
    return n;
}
