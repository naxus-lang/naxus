#pragma once
#include <signal.h>

// Opt in only for a foreground process whose owner closes all child
// channels after Ctrl-C. Leave ordinary applications' signal policy alone.
extern volatile sig_atomic_t nx_interrupt_pending;
