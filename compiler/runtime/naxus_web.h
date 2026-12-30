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
enum { NX_WEB_EVENTS = 1, NX_WEB_UPGRADED };
int nx_web_stream(int kind);
int nx_ws_open(const NaxusString *key, int status, size_t limit, int text_opcode,
               const NaxusString *suffix,
               const NaxusString *reason, const NaxusString *protocol, const NaxusString *mode);
int nx_web_location(const NaxusString *target);
int nx_web_location_query(const NaxusString *path, const NaxusString *key,
                          const NaxusString *value);
int nx_web_encrypted(void);
int nx_web_cookie(const NaxusString *name, const NaxusString *value,
                  const NaxusString *path, const NaxusString *domain,
                  int64_t seconds, int http_only, int secure,
                  const NaxusString *same_site, const NaxusString *expires);
const NaxusString *nx_web_header(const char *key);
void **nx_web_resource(int index, void (*release)(void *));
void nx_web_fail(int status);
void nx_web_stop(void);
