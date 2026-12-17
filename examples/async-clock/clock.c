// Deterministic test clock. Real boards substitute their timer and idle hook.
#include "../../runtime/naxus_clock.h"
static int64_t tick = 1;
int64_t nx_clock_ms(void) { return tick; }
void nx_clock_wait_until(int64_t t) {
  if ((tick == 1 && t != 3) || (tick == 3 && t != 41) || t <= tick)
    __builtin_trap();
  tick = t;
}
