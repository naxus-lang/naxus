#ifndef NAXUS_ASYNC_H
#define NAXUS_ASYNC_H

#include <stdint.h>

// Only the registration limit can be absent. Absolute time zero is valid.
// Keep aligned with NO_DEADLINE in async_flow/events.rs.
#define NX_ASYNC_NO_DEADLINE (-1)

// Compare scheduled instants, even if the executor wakes after both.
static inline int nx_async_timeout_first(int64_t limit, int64_t due) {
  return limit != NX_ASYNC_NO_DEADLINE && limit < due;
}

// Optional outer scope for C hosts invoking multiple Naxus entries.
// Pair on the same thread after all calls return, including on errors.
// Generated main and naxus_run already bracket each invocation.
void nx_async_runtime_enter(void);
void nx_async_runtime_leave(void);

#endif
