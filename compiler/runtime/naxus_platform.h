// Private single-window contract. Only work runs off the UI thread.
// The caller owns context until run returns. Copy event text before returning.
#pragma once
#include <stdbool.h>
#include <stdatomic.h>

typedef enum {
  NXTextChanged = 1, NXResize, NXFocus, NXComplete, NXRequestClose, NXRequestQuit,
  NXResolve, NXScale
} NXPlatformEventKind;
typedef enum { NXContinue = 0, NXFailed = 1, NXDeny = 10, NXDefer, NXAccept } NXReply;
typedef struct {
  NXPlatformEventKind kind;
  const char *text;
  int field;
  double width, height, scale;
} NXPlatformEvent;
typedef struct {
  void *context;
  NXReply (*deliver)(void *, const NXPlatformEvent *);
  void (*work)(void *, const atomic_bool *cancel);
  bool background;
} NXPlatform;

int nx_platform_run(NXPlatform platform);

typedef struct {
  NXPlatform platform;
  bool pending, closing, finished, failed, delivering;
  double scale;
} NXWindowState;

// Ignore stale events and duplicate requests. Only the outstanding decision
// can resolve a deferred close. Protocol errors follow cancellation cleanup.
static inline NXReply nx_dispatch(NXWindowState *s, NXPlatformEvent event) {
  bool request = event.kind == NXRequestClose || event.kind == NXRequestQuit;
  bool resolve = event.kind == NXResolve;
  if (s->closing || s->delivering || (request && s->pending) ||
      (resolve && !s->pending))
    return NXContinue;
  if (event.kind == NXScale) {
    if (!(event.scale > 0) || s->scale == event.scale)
      return NXContinue;
    s->scale = event.scale;
  }
  s->delivering = true;
  NXReply reply = s->platform.deliver(s->platform.context, &event);
  s->delivering = false;
  if (request && reply == NXDefer) {
    s->pending = true;
    return reply;
  }
  if (request || resolve) {
    s->pending = false;
    if (reply == NXDeny)
      return reply;
    s->failed = reply != NXAccept;
  } else if (reply == NXContinue) {
    return reply;
  } else {
    s->failed = true;
    s->pending = false;
  }
  s->closing = true;
  return s->failed ? NXFailed : NXAccept;
}
