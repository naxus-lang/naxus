#pragma once

// One pointer per OS thread. Darwin's native TLS descriptors add a file-backed
// data page to small task programs. A zero-initialized key keeps this state in
// BSS and creates the key only when the runtime actually needs it.
#ifdef __APPLE__
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdlib.h>

typedef struct {
  dispatch_once_t once;
  pthread_key_t key;
} NxThreadSlot;
#define NX_THREAD_SLOT static NxThreadSlot

static inline void nx_slot_create(void *ptr) {
  NxThreadSlot *slot = ptr;
  if (pthread_key_create(&slot->key, NULL)) abort();
}
static inline pthread_key_t nx_slot_key(NxThreadSlot *slot) {
  dispatch_once_f(&slot->once, slot, nx_slot_create);
  return slot->key;
}
static inline void *nx_slot_get(NxThreadSlot *slot) {
  return pthread_getspecific(nx_slot_key(slot));
}
static inline void nx_slot_set(NxThreadSlot *slot, void *value) {
  if (pthread_setspecific(nx_slot_key(slot), value)) abort();
}
#else
typedef void *NxThreadSlot;
#define NX_THREAD_SLOT static _Thread_local NxThreadSlot
static inline void *nx_slot_get(NxThreadSlot *slot) { return *slot; }
static inline void nx_slot_set(NxThreadSlot *slot, void *value) { *slot = value; }
#endif
