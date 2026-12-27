#pragma once
#include "naxus_string.h"
#include <stddef.h>
#include <stdint.h>
// Functions on the current request; a suspended stack is always resumed by
// its original loop. No connection, borrow, or SQL lease crosses threads.
int64_t nx_web_now(void);
int nx_web_active(void);
int nx_web_cancelled(void);
int nx_web_peer_closed(void);
// Only a single-worker server can issue these tokens. A waiter must
// unregister the token before returning or unwinding its suspended stack.
struct Client;
struct Client *nx_web_local_waiter(void);
void nx_web_wake_local(struct Client *waiter);
int nx_web_wait(int fd, short events, int64_t until);
// Request-local native I/O. 1 reads, 2 writes, 3 either. All deadlines
// are absolute monotonic milliseconds. Cleanup has its own short ceiling.
int nx_web_wait_io(int fd, int direction, int64_t until);
int nx_web_wait_cleanup(int fd, int direction, int64_t until);
void *nx_web_acquire(int64_t slot, int64_t limit, int64_t pending, int64_t until);
void nx_web_release(void *permit);
void *nx_web_take(void *permit, const char *key, void *(*open)(const char *),
                  void (*drop)(void *));
void nx_web_store(void *permit, void *value);
int nx_web_waiting(int64_t slot);
int nx_web_write(const void *p, size_t n);
int nx_web_read(void *p, size_t n);
int nx_web_stream(int status);
int nx_web_empty(void);
int nx_web_location(const NaxusString *target);
int nx_web_location_query(const NaxusString *path, const NaxusString *key,
                          const NaxusString *value);
int nx_web_cookie(const NaxusString *name, const NaxusString *value,
                  const NaxusString *path, const NaxusString *domain,
                  int64_t seconds, int http_only, int secure, int clear);
int nx_web_set_cookie(const NaxusString *name, const NaxusString *value, int http_only);
const NaxusString *nx_web_header(const char *key);
void **nx_web_resource(int index, void (*release)(void *));
void nx_web_fail(int status);
void nx_web_stop(void);
