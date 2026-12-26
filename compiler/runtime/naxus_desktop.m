// Private macOS adapter for the SDK's Phase 1 desktop code generator.
@import AppKit;
#import "naxus_desktop_store.h"

@interface NXPart : NSObject
@property int owner, event, kind;
@property(strong) NSNumber *generation;
@property(strong) id key;
@property(copy) NSString *text, *attribute;
@property(strong) NSControl *control;
@end
@implementation NXPart
@end

@interface NXScreen : NXScope <NSWindowDelegate, NSTextFieldDelegate>
@property NXEntry entry;
@property(strong) NSWindow *window;
@property(strong) NSMutableDictionary *parts;
@property(strong) NSMutableArray<NXPart *> *draft;
@property(strong) NSMutableArray *queue;
@property BOOL closing, delivering, scheduled, failed;
@property NSUInteger ticket;
@property(copy) void (^closed)(NXScreen *);
- (void)start;
- (void)flush;
- (void)send:(int)event part:(NXPart *)part value:(NSString *)value;
@end

static void appendPart(NXScreen *s, int owner, id key, int kind, NSString *text,
                       NSString *attribute, int event) {
  if (!s.owners[@(owner)])
    return;
  NXPart *p = [NXPart new];
  p.key = key;
  p.kind = kind;
  p.owner = owner;
  p.generation = s.owners[@(owner)];
  p.text = text ?: @"";
  p.attribute = attribute;
  p.event = event;
  [s.draft addObject:p];
}
void ui_element(NXScreen *s, int owner, int index, int kind, NSString *text,
                NSString *attribute, int event) {
  appendPart(s, owner, @(index), kind, text, attribute, event);
}
void ui_rows(NXScreen *s, int owner, int index, NSArray *rows, int key,
             int label) {
  for (NSArray *row in rows)
    appendPart(s, owner, @[ @(index), row[key] ], 6, [row[label] description],
               nil, 0);
}

@implementation NXScreen
- (void)detach:(int)owner {
  [super detach:owner];
  for (id key in self.parts.allKeys) {
    NXPart *p = self.parts[key];
    if (p.owner == owner)
      [self remove:p];
  }
}
- (void)remove:(NXPart *)p {
  NSControl *control = p.control;
  control.target = nil;
  control.action = NULL;
  control.nextKeyView = nil;
  if (p.kind == 4) {
    NSTextField *field = (NSTextField *)control;
    field.delegate = nil;
    NSText *editor = [field currentEditor];
    if (editor) {
      [self.window makeFirstResponder:nil];
      [self.window endEditingFor:nil];
      editor.string = @"";
      [editor.undoManager removeAllActions];
    }
    field.stringValue = @"";
    [self.window.undoManager removeAllActions];
  }
  [control removeFromSuperview];
  [self.parts removeObjectForKey:p.key];
}
- (void)controlTextDidChange:(NSNotification *)n {
  [self changed:n.object];
}
- (void)changed:(NSControl *)control {
  for (NXPart *p in self.parts.allValues) {
    if (p.control == control && p.event) {
      [self send:p.event part:p value:control.stringValue];
      return;
    }
  }
}
- (NSControl *)make:(NXPart *)p {
  if (p.kind == 4) {
    NSTextField *input = [NSTextField new];
    input.delegate = self;
    return input;
  }
  if (p.kind == 5)
    return [NSButton buttonWithTitle:@""
                              target:self
                              action:@selector(changed:)];
  NSTextField *label = [NSTextField labelWithString:@""];
  label.font = p.kind == 1 ? [NSFont boldSystemFontOfSize:22]
                           : [NSFont systemFontOfSize:15];
  return label;
}
- (void)render {
  self.draft = [NSMutableArray new];
  if (self.entry(self, NXRender, nil))
    [NSException raise:NSInternalInconsistencyException format:@"render"];
  NSMutableSet *next = [NSMutableSet new];
  for (NXPart *p in self.draft) {
    if ([next containsObject:p.key]) {
      self.draft = nil;
      [NSException raise:NSInvalidArgumentException
                  format:@"duplicate desktop key"];
    }
    [next addObject:p.key];
  }
  for (id key in self.parts.allKeys)
    if (![next containsObject:key])
      [self remove:self.parts[key]];
  NSView *content = self.window.contentView;
  CGFloat y = NSHeight(content.bounds) - 18;
  for (NXPart *p in self.draft) {
    NXPart *prior = self.parts[p.key];
    NSControl *c = prior.control ?: [self make:p];
    p.control = c;
    self.parts[p.key] = p;
    if (p.attribute && ![prior.attribute isEqual:p.attribute])
      NX_UI_TRACE(self, "write", 3);
    if (!prior)
      [content addSubview:c];
    if (p.kind == 5) {
      NSButton *button = (NSButton *)c;
      if (![button.title isEqual:p.text])
        button.title = p.text;
    } else if (![c.stringValue isEqual:p.text]) {
      NSTextView *editor = p.kind == 4 ? (NSTextView *)c.currentEditor : nil;
      if (!editor.hasMarkedText) {
        if (p.kind == 4)
          NX_UI_TRACE(self, "write", 0);
        if (p.kind == 2)
          NX_UI_TRACE(self, "paragraph", [p.key integerValue]);
        c.stringValue = p.text;
        if (editor && ![editor.string isEqual:p.text])
          editor.string = p.text;
      }
    }
    CGFloat height = MAX(22, c.fittingSize.height);
    y -= height;
    CGFloat indent = p.kind == 6 ? 42 : 22;
    c.frame = NSMakeRect(indent, y,
                         MAX(1, NSWidth(content.bounds) - indent - 22), height);
    c.autoresizingMask = NSViewWidthSizable | NSViewMinYMargin;
    y -= 9;
  }
  self.draft = nil;
}
- (void)schedule {
  if (self.scheduled || self.closing)
    return;
  self.scheduled = YES;
  NSUInteger ticket = ++self.ticket;
  __weak NXScreen *weak = self;
  dispatch_async(dispatch_get_main_queue(), ^{
    NXScreen *s = weak;
    if (s && s.scheduled && s.ticket == ticket)
      [s flush];
  });
}
- (void)flush {
  if (self.closing)
    return;
  if (self.delivering) {
    self.scheduled = NO;
    [self schedule];
    return;
  }
  self.scheduled = NO;
  if (!self.pending.count)
    return;
  [self.pending removeAllObjects];
  [self send:NXRender part:nil value:nil];
}
- (void)finish {
  self.closing = YES;
  self.scheduled = NO;
  ++self.ticket;
  [self.queue removeAllObjects];
  [self.pending removeAllObjects];
  self.window.delegate = nil;
  self.window.initialFirstResponder = nil;
  NSText *editor = [self.window fieldEditor:NO forObject:nil];
  @try {
    self.entry(self, NXDestroy, nil);
  } @finally {
    for (NXPart *p in self.parts.allValues)
      [self remove:p];
    [self.subscriptions removeAllObjects];
    [self.outputs removeAllObjects];
    [self.owners removeAllObjects];
    [self.pending removeAllObjects];
    editor.string = @"";
    [editor.undoManager removeAllActions];
    [self.window.undoManager removeAllActions];
    [self.window orderOut:nil];
    [self.window close];
    self.window = nil;
    if (self.closed)
      self.closed(self);
  }
}
- (void)send:(int)event part:(NXPart *)part value:(NSString *)value {
  NSAssert(NSThread.isMainThread, @"main thread required");
  if (self.closing)
    return;
  // Snapshot text now, even when the same editor changes again before delivery.
  [self.queue
      addObject:@[ @(event), part ?: NSNull.null, [value copy] ?: @"" ]];
  if (self.delivering)
    return;
  self.delivering = YES;
  @try {
    while (self.queue.count && !self.closing) {
      NSArray *frame = self.queue.firstObject;
      [self.queue removeObjectAtIndex:0];
      int kind = [frame[0] intValue];
      if (frame[1] != NSNull.null) {
        NXPart *p = frame[1];
        if (![self.owners[@(p.owner)] isEqual:p.generation] ||
            [self.parts[p.key] control] != p.control)
          continue;
      }
      @try {
        if (kind == NXRender) {
          [self render];
          continue;
        }
        self.initializing = kind == NXMount || kind == NXAttach;
        int answer = self.entry(self, kind, frame[2]);
        self.initializing = NO;
        if (kind == NXClose || kind == NXQuit) {
          if (answer == 12)
            [self finish];
        } else if (answer) {
          [NSException raise:NSInternalInconsistencyException
                      format:@"invalid event %d", kind];
        }
      } @catch (NSException *error) {
        fprintf(stderr, "desktop: %s\n", error.reason.UTF8String);
        self.initializing = NO;
        if (kind == NXMount || !self.window.visible) {
          self.failed = YES;
          if (!self.closing)
            [self finish];
        }
      }
    }
  } @finally {
    self.delivering = NO;
  }
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
  [self send:NXClose part:nil value:nil];
  return NO;
}
- (void)start {
  self.parts = [NSMutableDictionary new];
  self.queue = [NSMutableArray new];
  self.window = [[NSWindow alloc]
      initWithContentRect:NSMakeRect(120, 200, 460, 460)
                styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                          NSWindowStyleMaskResizable
                  backing:NSBackingStoreBuffered
                    defer:NO];
  self.window.releasedWhenClosed = NO;
  self.window.delegate = self;
  self.window.title = @"Naxus";
  [self send:NXMount part:nil value:nil];
  [self send:NXRender part:nil value:nil];
  [self.window makeKeyAndOrderFront:nil];
}
@end

@interface NXApplication : NSObject <NSApplicationDelegate>
@property NXEntry entry;
@property(strong) NSMutableArray<NXScreen *> *screens;
@property int status;
- (NXScreen *)open;
@end
@implementation NXApplication
- (NXScreen *)open {
  NXScreen *s = [NXScreen new];
  s.entry = self.entry;
  [self.screens addObject:s];
  __weak NXApplication *weak = self;
  s.closed = ^(NXScreen *screen) {
    NXApplication *app = weak;
    if (screen.failed)
      app.status = 1;
    [app.screens removeObjectIdenticalTo:screen];
    if (!app.screens.count) {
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
  };
  [s start];
  return s;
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
  self.screens = [NSMutableArray new];
  [self open];
  [NSApp activate];
}
- (NSApplicationTerminateReply)applicationShouldTerminate:
    (NSApplication *)sender {
  for (NXScreen *s in [self.screens copy])
    [s send:NXQuit part:nil value:nil];
  return NSTerminateCancel;
}
@end

int ui_run(NXEntry entry) {
  @autoreleasepool {
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
    NXApplication *app = [NXApplication new];
    app.entry = entry;
    NSApp.delegate = app;
    [NSApp run];
    NSApp.delegate = nil;
    return app.status;
  }
}
