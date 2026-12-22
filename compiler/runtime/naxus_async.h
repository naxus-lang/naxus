#ifndef NAXUS_ASYNC_H
#define NAXUS_ASYNC_H

// Optional outer scope for C hosts invoking multiple Naxus entries.
// Pair on the same thread after all calls return, including on errors.
// Generated main and naxus_run already bracket each invocation.
void nx_async_runtime_enter(void);
void nx_async_runtime_leave(void);

#endif
