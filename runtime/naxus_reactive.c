// Single-threaded, app-owned scalar sources. A subscriber owns its cancellation
// tickets. No pointer into the resizable table survives a callback.
#include "naxus_memory.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef void (*Callback)(void *, int64_t, void *);
typedef struct {
  uint64_t generation;
  size_t prev, next;
  void *owner;
  Callback call;
} Slot;
typedef struct Source {
  Slot *slots;
  NxRegion *arena;
  struct Ticket *tickets;
  int kind;
  size_t capacity, head, tail, available;
  int dispatching, dirty;
} Source;
typedef struct Ticket {
  Source *source;
  size_t index;
  uint64_t generation;
  struct Ticket *next;
} Ticket;

static Source closed;

static int reserve(Source *s) {
  if (s->available)
    return 1;
  if (s->arena)
    return 0;
  size_t old = s->capacity;
  if (old > (SIZE_MAX / sizeof(Slot) - 1) / 2)
    return 0;
  size_t cap = old ? old * 2 : 4;
  Slot *slots = realloc(s->slots, (cap + 1) * sizeof(Slot));
  if (!slots)
    return 0;
  s->slots = slots;
  s->capacity = cap;
  for (size_t i = cap; i > old; --i) {
    slots[i] = (Slot){.next = s->available};
    s->available = i;
  }
  return 1;
}

typedef NxRegion *(*ArenaFactory)(size_t);

// Arena mode reserves one reusable ticket per slot. The app owns the
// region, so a child subscription can never outlive the backing storage.
int nx_rx_bind_ex(Source **field, Ticket **tickets, void *owner, Callback call,
                  int kind, int64_t capacity, ArenaFactory create) {
  if (*field == &closed)
    return 1;
  if (!*field) {
    if (capacity < 0 || capacity > 65536 || (capacity && !create))
      return 0;
    NxRegion *region = capacity ? create(0) : NULL;
    if (capacity && !region)
      return 0;
    Source *s = nx_zero(region, sizeof(Source));
    if (region && s) {
      s->slots = nx_zero(region, (capacity + 1) * sizeof(Slot));
      s->tickets = nx_zero(region, (capacity + 1) * sizeof(Ticket));
      if (!s->slots || !s->tickets)
        s = NULL;
    }
    if (!s) {
      if (region)
        region->close(region->context);
      return 0;
    }
    s->kind = kind;
    s->arena = region;
    s->capacity = capacity;
    for (size_t i = capacity; i; --i) {
      s->slots[i].next = s->available;
      s->available = i;
    }
    *field = s;
  }
  Source *s = *field;
  if (s->kind != kind || !reserve(s))
    return 0;
  size_t i = s->available;
  Ticket *ticket = s->arena ? s->tickets + i : malloc(sizeof *ticket);
  if (!ticket)
    return 0;
  Slot *slot = &s->slots[i];
  s->available = slot->next;
  *slot = (Slot){slot->generation + 1, s->tail, 0, owner, call};
  if (s->tail)
    s->slots[s->tail].next = i;
  else
    s->head = i;
  s->tail = i;
  *ticket = (Ticket){s, i, slot->generation, *tickets};
  *tickets = ticket;
  return 1;
}

int nx_rx_bind(Source **field, Ticket **tickets, void *owner, Callback call) {
  return nx_rx_bind_ex(field, tickets, owner, call, 0, 0, NULL);
}

static void unlink_slot(Source *s, size_t i) {
  Slot *slot = &s->slots[i];
  if (slot->prev)
    s->slots[slot->prev].next = slot->next;
  else
    s->head = slot->next;
  if (slot->next)
    s->slots[slot->next].prev = slot->prev;
  else
    s->tail = slot->prev;
  if (slot->generation != UINT64_MAX) {
    slot->next = s->available;
    s->available = i;
  }
}

void nx_rx_detach(Ticket **tickets) {
  while (*tickets) {
    Ticket *t = *tickets;
    *tickets = t->next;
    Source *s = t->source;
    Slot *slot = &s->slots[t->index];
    if (slot->generation == t->generation && slot->call) {
      slot->call = NULL;
      slot->owner = NULL;
      if (!s->dispatching)
        unlink_slot(s, t->index);
      else
        s->dirty = 1;
    }
    nx_release(s->arena, t);
  }
}

int nx_rx_emit(Source **field, int64_t value, void *state) {
  Source *s = *field;
  if (!s || s == &closed)
    return 1;
  if (s->dispatching)
    return -1;
  s->dispatching = 1;
  size_t stop = s->tail;
  int32_t error = 0;
  for (size_t i = s->head; i; i = s->slots[i].next) {
    Slot current = s->slots[i];
    if (current.call) {
      switch (s->kind) {
      case 1: {
        double number;
        memcpy(&number, &value, sizeof number);
        ((void (*)(void *, double, void *))current.call)(current.owner, number,
                                                         state);
        break;
      }
      case 2:
        ((void (*)(void *, uint8_t, void *))current.call)(
            current.owner, (uint8_t)value, state);
        break;
      case 3:
        ((void (*)(void *, void *, void *))current.call)(
            current.owner, (void *)(uintptr_t)value, state);
        break;
      default:
        current.call(current.owner, value, state);
      }
    }
    memcpy(&error, state, sizeof error);
    if (error || i == stop)
      break;
  }
  s->dispatching = 0;
  if (!s->dirty)
    return error ? 0 : 1;
  s->dirty = 0;
  for (size_t i = s->head, next; i; i = next) {
    next = s->slots[i].next;
    if (!s->slots[i].call)
      unlink_slot(s, i);
  }
  return error ? 0 : 1;
}

// Only the outer app boundary closes sources, after all child and app owners
// have detached. A closed field rejects later registrations during close().
void nx_rx_close(Source **field) {
  Source *s = *field;
  *field = &closed;
  if (s && s != &closed) {
    if (s->arena) {
      s->arena->close(s->arena->context);
      return;
    }
    free(s->slots);
    free(s);
  }
}
