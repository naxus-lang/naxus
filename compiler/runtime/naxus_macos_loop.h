#pragma once
@import AppKit;

static inline void nx_mac_run(id<NSApplicationDelegate> owner) {
  [NSApplication sharedApplication];
#ifdef NX_UI_OFFSCREEN
  [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
#else
  [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
#endif
  NSApp.delegate = owner;
  @try {
    [NSApp run];
  } @finally {
    NSApp.delegate = nil;
  }
}

static inline void nx_mac_stop(void) {
  [NSApp stop:nil];
  [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                      location:NSZeroPoint
                                 modifierFlags:0
                                     timestamp:0
                                  windowNumber:0
                                       context:nil
                                       subtype:0
                                         data1:0
                                         data2:0]
           atStart:YES];
}
