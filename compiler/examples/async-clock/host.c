// Exercise the freestanding entry ABI on a POSIX host.
#define _POSIX_C_SOURCE 200809L
#include "../../runtime/naxus_clock.h"
#include <time.h>
int64_t nx_clock_ms(void) {
  struct timespec t;
  if (clock_gettime(CLOCK_MONOTONIC, &t))
    __builtin_trap();
  return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
void nx_clock_wait_until(int64_t deadline) {
  int64_t ms;
  while ((ms = deadline - nx_clock_ms()) > 0) {
    struct timespec delay = {ms / 1000, (ms % 1000) * 1000000};
    nanosleep(&delay, NULL);
  }
}
