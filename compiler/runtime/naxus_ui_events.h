// Per-element state. Pointer coordinates use the same top-left points as layout.
#pragma once
#import "naxus_ui_layout.h"

typedef enum { NXMove, NXDown, NXDrag, NXUp, NXLeave, NXCancel } NXPointerPhase;
typedef enum { NXNoKey, NXSpace, NXReturn } NXActivationKey;

static inline BOOL buttonContains(NXElement *node, double x, double y) {
  NXBox b = node.layout.visible;
  return NX_UI_CALL(contains, x, y, b.x, b.y, b.width, b.height);
}

@interface NXButtonState : NSObject
@property BOOL focused, hovered, captured;
@property NXActivationKey key;
@property(readonly) BOOL pressed;
- (BOOL)pointer:(NXPointerPhase)phase inside:(BOOL)inside;
- (BOOL)activation:(NXActivationKey)key down:(BOOL)down repeat:(BOOL)repeat
         composing:(BOOL)composing;
@end

@implementation NXButtonState
- (BOOL)pressed { return NX_UI_CALL(pressed, _captured, _hovered, _key); }
- (BOOL)pointer:(NXPointerPhase)phase inside:(BOOL)inside {
  int64_t next = NX_UI_CALL(pointer, phase, inside, _captured, _key);
  if (phase == NXCancel)
    _key = NXNoKey;
  _hovered = (next & 1) != 0;
  _captured = (next & 2) != 0;
  return (next & 4) != 0;
}
- (BOOL)activation:(NXActivationKey)key down:(BOOL)down repeat:(BOOL)repeat
         composing:(BOOL)composing {
  int64_t next = NX_UI_CALL(keyboard, _key, key, _focused, _captured,
                            down, repeat, composing);
  _key = (NXActivationKey)(next & 3);
  return (next & 4) != 0;
}
@end
