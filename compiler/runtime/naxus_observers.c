// Storage for self-hosted observer tickets and suspended task groups.
// The generated delivery function owns admission, mapping and sink selection.
#include "naxus_thread_slot.h"
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

typedef struct Group Group;
typedef struct Source Source;
typedef struct Ticket Ticket;
typedef int64_t (*Map)(void *, int64_t, void *);
typedef void (*Sink)(void *, int64_t, void *);
extern int nx_rx_bind(Source **, Ticket **, void *, Sink);
extern void nx_rx_detach(Ticket **);
extern void nx_tasks_drain(Group *, Sink, void *, void *);
extern void nx_tasks_discard(Group **);

// The prefix through finish is %rx.slot in LocalEvents. A registration
// has either terminal notifications or a queue, never both. Its generated
// finish hook distinguishes terminal notification (0) from joining (1).
typedef struct Subscription {
  void *owner;
  int64_t remaining;
  Map map;
  Sink sink;
  Group *pending;
  int64_t width;
  Sink finish;
  Ticket *ticket;
  struct Subscription *next;
} Subscription;

_Static_assert(offsetof(Subscription, remaining) == sizeof(void *) &&
               offsetof(Subscription, map) == sizeof(void *) + sizeof(int64_t) &&
               offsetof(Subscription, width) == 4 * sizeof(void *) + sizeof(int64_t) &&
               offsetof(Subscription, finish) == 4 * sizeof(void *) + 2 * sizeof(int64_t),
               "unexpected observer layout");

NX_THREAD_SLOT head;

void *nx_rx_register(Source **source, void *owner, Map map, Sink sink,
                     int64_t take, int64_t width, Sink deliver, Sink finish) {
  Subscription *s = calloc(1, sizeof *s);
  if (!s) return NULL;
  *s = (Subscription){owner ? owner : &s->remaining, take, map, sink, NULL,
                      width, finish, NULL, nx_slot_get(&head)};
  if (!nx_rx_bind(source, &s->ticket, s, deliver)) {
    free(s);
    return NULL;
  }
  nx_slot_set(&head, s);
  return s;
}

void nx_rx_on_end(Subscription *s, Sink terminal) {
  s->finish = terminal;
}

void nx_unsubscribe(Subscription *s) {
  nx_rx_detach(&s->ticket);
  nx_tasks_discard(&s->pending);
  s->finish = NULL;
  s->owner = NULL;
}

// An explicit unsubscribe leaves a reusable handle. The last lexical
// owner also releases that handle, so a loop retains no dead tickets.
void nx_rx_release(Subscription *s) {
  Subscription *first = nx_slot_get(&head);
  Subscription **p = &first;
  while (*p && *p != s) p = &(*p)->next;
  if (!*p) return;
  *p = s->next;
  nx_slot_set(&head, first);
  nx_unsubscribe(s);
  free(s);
}

void nx_unbind_owner(void *owner) {
  Subscription *s = nx_slot_get(&head);
  while (s) {
    Subscription *next = s->next;
    if (s->owner == owner) nx_rx_release(s);
    s = next;
  }
}

void nx_rx_join(Subscription *s, void *failed) {
  if (!s->ticket || *(unsigned char *)failed) return;
  if (s->finish) s->finish(s->owner, 1, failed);
  nx_tasks_drain(s->pending, s->sink, s->owner, failed);
}

void nx_observers_free(void) {
  Subscription *s;
  while ((s = nx_slot_get(&head)) != NULL) {
    nx_slot_set(&head, s->next);
    nx_unsubscribe(s);
    free(s);
  }
}
