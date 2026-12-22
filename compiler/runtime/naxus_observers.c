// Ownership and asynchronous admission for generated integer observers.
// Dispatch and subscription order are provided by the shared reactive runtime.
#include "naxus_thread_slot.h"
#include <stdint.h>
#include <stdlib.h>

typedef struct Group Group;
typedef struct Source Source;
typedef struct Ticket Ticket;
typedef int64_t (*Map)(void *, int64_t, void *);
typedef void (*Sink)(void *, int64_t, void *);
extern int nx_rx_bind(Source **, Ticket **, void *, Sink);
extern void nx_rx_detach(Ticket **);
extern int nx_rx_emit(Source **, int64_t, void *);
extern void nx_rx_close(Source **);
extern void nx_tasks_admit(Group **, Map, Sink, void *, int64_t, int64_t, void *);
extern void nx_tasks_drain(Group *, Sink, void *, void *);
extern void nx_tasks_free(Group *);

typedef struct Subscription {
  Source **source;
  Ticket *ticket;
  void *owner;
  Map map;
  Sink sink;
  int64_t remaining, width;
  Group *pending;
  struct Subscription *next;
} Subscription;

NX_THREAD_SLOT head;

static void accept(void *ctx, int64_t n, void *failed) {
  Subscription *s = ctx;
  if (!s->remaining) return;
  if (s->remaining > 0) s->remaining--;
  if (s->width) {
    nx_tasks_admit(&s->pending, s->map, s->sink, s->owner, s->width, n, failed);
    return;
  }
  if (s->map) n = s->map(s->owner, n, failed);
  if (!*(unsigned char *)failed) s->sink(s->owner, n, failed);
}

void *nx_observe(Source **source, void *owner, Map map, Sink sink,
                 int64_t take, int64_t width) {
  Subscription *s = calloc(1, sizeof *s);
  if (!s) return NULL;
  *s = (Subscription){source, NULL, owner, map, sink, take, width, NULL, nx_slot_get(&head)};
  if (!nx_rx_bind(source, &s->ticket, s, accept)) {
    free(s);
    return NULL;
  }
  nx_slot_set(&head, s);
  return s;
}

void nx_unsubscribe(Subscription *s) {
  nx_rx_detach(&s->ticket);
  nx_tasks_free(s->pending);
  s->pending = NULL;
}

void nx_unbind_owner(void *owner) {
  for (Subscription *s = nx_slot_get(&head); s; s = s->next)
    if (s->owner == owner) nx_unsubscribe(s);
}

void nx_complete(Source **source, void *failed) {
  for (Subscription *s = nx_slot_get(&head); s; s = s->next) {
    if (s->source != source) continue;
    nx_tasks_drain(s->pending, s->sink, s->owner, failed);
    nx_unsubscribe(s);
  }
  nx_rx_close(source);
}

void nx_observers_free(void) {
  Subscription *s;
  while ((s = nx_slot_get(&head)) != NULL) {
    nx_slot_set(&head, s->next);
    nx_unsubscribe(s);
    free(s);
  }
}
