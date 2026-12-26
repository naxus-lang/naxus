#pragma once
@import AppKit;
#include "naxus_platform.h"

// AppKit side only. Subclasses can observe the same window in SDK tests.
@interface NXMacWindowHost : NSObject <NSApplicationDelegate, NSWindowDelegate, NSTextFieldDelegate> {
@protected
  NXWindowState state;
  atomic_bool cancelled;
}
@property(strong) NSWindow *window;
@property(strong) NSTextField *first, *second;
- (int)run:(NXPlatform)platform;
- (void)start;
- (void)installContent;
- (void)opened;
- (void)accepted;
- (void)completed;
- (void)disposed;
- (void)send:(NXPlatformEvent)event;
- (void)scaleChanged:(double)scale;
@end
