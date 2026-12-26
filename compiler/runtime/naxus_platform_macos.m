#import "naxus_platform_macos.h"
#import "naxus_macos_loop.h"

// Report focus separately from the first edit (Tab alone is sufficient).
@interface NXMacWindow : NSWindow
@property(weak) NSTextField *top, *bottom;
@property int lastFocus;
@property BOOL closing;
@end
@implementation NXMacWindow
- (BOOL)makeFirstResponder:(NSResponder *)responder {
  BOOL ok = [super makeFirstResponder:responder];
  if (ok && !self.closing && self.delegate && self.firstResponder) {
    int current = self.top.currentEditor == self.firstResponder      ? 1
                  : self.bottom.currentEditor == self.firstResponder ? 2
                                                                     : 0;
    if (current && current != self.lastFocus)
      [(NXMacWindowHost *)self.delegate send:(NXPlatformEvent){.kind = NXFocus, .field = current}];
    if (current)
      self.lastFocus = current;
  }
  return ok;
}
@end


@implementation NXMacWindowHost
- (int)run:(NXPlatform)platform {
  if (!platform.deliver || !platform.work || !NSThread.isMainThread || NSApp.running)
    return 1;
  state.platform = platform;
  nx_mac_run(self);
  return state.failed || !state.finished || !state.closing || state.pending || self.window;
}
- (void)opened {}
- (void)accepted {}
- (void)completed {}
- (void)disposed { nx_mac_stop(); }

- (void)send:(NXPlatformEvent)event {
  NSAssert(NSThread.isMainThread, @"main thread required");
  NXReply reply = nx_dispatch(&state, event);
  if (reply == NXDefer) {
    __weak NSWindow *source = self.window;
    dispatch_async(dispatch_get_main_queue(), ^{
      if (source && source == self.window && state.pending)
        [self send:(NXPlatformEvent){.kind = NXResolve}];
    });
  } else if (reply == NXAccept || reply == NXFailed) {
    ((NXMacWindow *)self.window).closing = YES;
    atomic_store(&cancelled, true);
    [self accepted];
    if (state.finished)
      dispatch_async(dispatch_get_main_queue(), ^{ [self finish]; });
  }
}
- (void)controlTextDidChange:(NSNotification *)n {
  if (n.object && (n.object == self.first || n.object == self.second)) {
    NSString *value = [[n.object stringValue] copy];
    [self send:(NXPlatformEvent){.kind = NXTextChanged, .field = n.object == self.first ? 1 : 2,
                         .text = value.UTF8String}];
  }
}
- (void)windowDidResize:(NSNotification *)n {
  if (n.object && n.object == self.window) {
    NSSize size = self.window.contentView.bounds.size;
    [self send:(NXPlatformEvent){.kind = NXResize, .width = size.width, .height = size.height,
                         .scale = self.window.backingScaleFactor}];
  }
}
- (void)scaleChanged:(double)scale {
  [self send:(NXPlatformEvent){.kind = NXScale, .scale = scale}];
}
- (void)windowDidChangeBackingProperties:(NSNotification *)n {
  if (n.object && n.object == self.window)
    [self scaleChanged:self.window.backingScaleFactor];
}
- (void)finish {
  if (!state.closing || !state.finished || !self.window)
    return;
  self.first.delegate = nil;
  self.second.delegate = nil;
  self.window.delegate = nil;
  // Only after acceptance. Do not erase text on a denied or pending close.
  NSText *editor = [self.window fieldEditor:NO forObject:nil];
  [self.window makeFirstResponder:nil];
  [self.window endEditingFor:nil];
  self.first.stringValue = @"";
  self.second.stringValue = @"";
  editor.string = @"";
  [editor.undoManager removeAllActions];
  [self.window.undoManager removeAllActions];
  if (self.first.stringValue.length || self.second.stringValue.length ||
      editor.string.length || editor.undoManager.canUndo || self.window.undoManager.canUndo)
    state.failed = true;
  [self.window orderOut:nil];

  self.first.nextKeyView = nil;
  self.second.nextKeyView = nil;
  self.window.initialFirstResponder = nil;

  [self.first removeFromSuperview];
  [self.second removeFromSuperview];
  [self.window close];
  self.window = nil;
  self.first = nil;
  self.second = nil;
  [self disposed];
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
  if (sender && sender == self.window)
    [self send:(NXPlatformEvent){.kind = NXRequestClose}];
  return NO;
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
  [self send:(NXPlatformEvent){.kind = NXRequestQuit}];
  return NSTerminateCancel;
}
- (void)applicationDidFinishLaunching:(NSNotification *)n {
  NSMenu *bar = [NSMenu new];
  NSMenuItem *item = [bar addItemWithTitle:@"" action:NULL keyEquivalent:@""];
  item.submenu = [NSMenu new];
  [item.submenu addItemWithTitle:@"Quit"
                          action:@selector(terminate:)
                   keyEquivalent:@"q"];
  [item.submenu addItemWithTitle:@"Close"
                          action:@selector(performClose:)
                   keyEquivalent:@"w"];
  NSApp.mainMenu = bar;
  [self start];
}
- (void)installContent {
  NXMacWindow *window = (NXMacWindow *)self.window;
  self.first = [[NSTextField alloc] initWithFrame:NSMakeRect(24, 98, 390, 28)];
  self.second = [[NSTextField alloc] initWithFrame:NSMakeRect(24, 40, 390, 28)];
  window.top = self.first;
  window.bottom = self.second;
  self.first.nextKeyView = self.second;
  self.second.nextKeyView = self.first;
  for (NSTextField *f in @[ self.first, self.second ]) {
    f.delegate = self;
    [self.window.contentView addSubview:f];
  }
}
- (void)start {
  NXPlatform platform = state.platform;
  state = (NXWindowState){.platform = platform};
  atomic_store(&cancelled, false);
  NXMacWindow *window = [[NXMacWindow alloc]
      initWithContentRect:NSMakeRect(100, 200, 460, 160)
                styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                          NSWindowStyleMaskResizable
                  backing:NSBackingStoreBuffered
                    defer:NO];
  self.window = window;
  state.scale = window.backingScaleFactor;
  self.window.releasedWhenClosed = NO;
  self.window.title = @"Naxus M31.1";
  self.window.delegate = self;
  [self installContent];
  if (platform.background)
    [window orderBack:nil];
  else {
    [window makeKeyAndOrderFront:nil];
    [NSApp activate];
  }
  if (self.first)
    [window makeFirstResponder:self.first];
  [window display];
  [self opened];
  dispatch_group_t group = dispatch_group_create();
  dispatch_group_async(group, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
    @autoreleasepool {
      platform.work(platform.context, &cancelled);
    }
  });
  dispatch_group_notify(group, dispatch_get_main_queue(), ^{
    state.finished = true;
    [self completed];
    if (state.closing)
      [self finish];
    else
      [self send:(NXPlatformEvent){.kind = NXComplete}];
  });
}
@end

int nx_platform_run(NXPlatform platform) {
  @autoreleasepool {
    return [[NXMacWindowHost new] run:platform];
  }
}
