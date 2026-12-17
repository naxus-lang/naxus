// AArch64 generic timer smoke test. The host must permit CNTVCT_EL0 reads.
// Replace the polling hook with a board interrupt/idle driver for deployment.
#include "../../runtime/naxus_clock.h"
int64_t nx_clock_ms(void) {
  uint64_t ticks, hz;
  __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
  __asm__ volatile("isb; mrs %0, cntvct_el0" : "=r"(ticks));
  return (int64_t)((ticks / hz) * 1000 + (ticks % hz) * 1000 / hz);
}
void nx_clock_wait_until(int64_t deadline) {
  while (nx_clock_ms() < deadline)
    __asm__ volatile("yield");
}
