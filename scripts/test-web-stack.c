// Two independent rounding modes and a stack-local counter must survive
// repeated switches on the same worker, including the final handoff.
#include "naxus_stack.h"
#include <assert.h>
#include <fenv.h>
#include <stdio.h>
#include <stdlib.h>

static Stack root, fiber;
static int ticks;
static void inner(void) {
  stack_arrived(&fiber, &root);
  assert(fesetround(FE_UPWARD) == 0);
  volatile int local = 0;
  for (int i = 1; i <= 50000; i++) {
    assert(fegetround() == FE_UPWARD);
    assert(++local == i);
    ticks++;
    stack_switch(&fiber, &root, i == 50000);
  }
  abort();
}
int main(void) {
  size_t n = 256 * 1024;
  void *p = malloc(n);
  assert(p && !fesetround(FE_DOWNWARD));
  stack_init(&fiber, p, n, inner);
  for (int i = 1; i <= 50000; i++) {
    stack_switch(&root, &fiber, 0);
    assert(ticks == i);
    assert(fegetround() == FE_DOWNWARD);
  }
  free(p);
  puts("50000 switches: stack locals + FP rounding OK");
}
