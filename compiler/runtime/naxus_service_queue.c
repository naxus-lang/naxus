#include "naxus_application.h"
#include "naxus_web.h"

// The request can unwind past its dispatch frame. Keep one allocation per
// bridge, linked until cancellation and released by nx_app_keep. The borrowed
// words (capacity, first, count, closed, data) are shared with local streams.
typedef struct Queue {
    struct Queue *previous;
    Word words[];
} Queue;

// One generated cancellation routine serves every queue in this application.
extern void nx_stream_cancel(Word *);

static void unsubscribe(void *ptr) {
    for (Queue *q = ptr; q; q = q->previous) {
        nx_stream_cancel(q->words);
    }
}

Word nx_app_buffer(Context *c, Word capacity) {
    if (!capacity || capacity > (SIZE_MAX - sizeof(Queue)) / sizeof(Word) - 4)
        nx_app_abort(c);
    Queue *q = nx_app_alloc(c, sizeof *q + (capacity + 4) * sizeof(Word));
    q->words[0] = capacity;
    q->previous = c->subscriptions;
    c->subscriptions = q;
    c->unsubscribe = unsubscribe;
    return (Word)q;
}

// Check the connection before lending storage. The access tag lets
// diagnostic builds trace a read or write without inspecting queue state.
Word *nx_app_queue(Context *c, Word handle, Word access) {
    (void)access;
    if (!handle || nx_web_cancelled()) nx_app_abort(c);
    return ((Queue *)handle)->words;
}
