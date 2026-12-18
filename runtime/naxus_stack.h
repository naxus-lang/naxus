#pragma once
#include <stdint.h>
#include <string.h>
#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define NX_SAN_FIBER
#endif
#endif
#if defined(__SANITIZE_ADDRESS__) || defined(NX_SAN_FIBER)
#include <sanitizer/common_interface_defs.h>
#define NX_FIBER_ASAN 1
#endif

// Exactly one stack is active per worker. No suspension crosses threads.
typedef struct {
  void *sp;
#ifdef NX_FIBER_ASAN
  void *fake;
  const void *bottom;
  size_t size;
#endif
} Stack;
extern void nx_web_switch(void **saved, void *next);
static inline void stack_init(Stack *ctx, void *bottom, size_t size,
                              void (*entry)(void)) {
  uintptr_t *top = (uintptr_t *)((char *)bottom + size);
#if defined(__aarch64__)
  uintptr_t *frame = top - 22;
  memset(frame, 0, 176);
  frame[11] = (uintptr_t)entry;
  __asm__ volatile("mrs %0, fpcr" : "=r"(frame[20]));
#elif defined(__x86_64__)
  // Leave a sentinel return address and the SysV entry alignment.
  uintptr_t *frame = top - 9;
  memset(frame, 0, 72);
  frame[7] = (uintptr_t)entry;
  __asm__ volatile("stmxcsr (%0)\n\tfnstcw 4(%0)" ::"r"(frame) : "memory");
#else
#error Unsupported web stack ABI
#endif
  ctx->sp = frame;
#ifdef NX_FIBER_ASAN
  ctx->fake = NULL;
  ctx->bottom = bottom;
  ctx->size = size;
#endif
}
static inline void stack_arrived(Stack *current, Stack *previous) {
#ifdef NX_FIBER_ASAN
  __sanitizer_finish_switch_fiber(current->fake, &previous->bottom,
                                  &previous->size);
#else
  (void)current;
  (void)previous;
#endif
}
static inline void stack_switch(Stack *from, Stack *to, int final) {
#ifdef NX_FIBER_ASAN
  __sanitizer_start_switch_fiber(final ? NULL : &from->fake, to->bottom,
                                 to->size);
#else
  (void) final;
#endif
  nx_web_switch(&from->sp, to->sp);
  stack_arrived(from, to);
}
