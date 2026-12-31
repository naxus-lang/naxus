// Drive the generated application on its own hidden AppKit window.
#define NX_UI_OFFSCREEN 1
#import "naxus_desktop.m"

#define CHECK(condition) do { if (!(condition)) { \
  fprintf(stderr, "textarea:%d: %s\n", __LINE__, #condition); exit(1); } } while (0)
static NXPart *field(NXScreen *screen, int kind, NSUInteger index) {
  for (id key in screen.layoutKeys) {
    NXPart *part = screen.parts[key];
    if (part.kind == kind && !index--)
      return part;
  }
  return nil;
}

static void exercise(NXScreen *screen) {
  CHECK(!screen.window.visible && !NSApp.active && !screen.failed);
  NXPart *part = field(screen, 4, 0);
  NXTextArea *area = (id)part.control;
  CHECK([area isKindOfClass:NXTextArea.class]);
  NXEditBuffer *buffer = area.row.buffer;
  NSString *initial = [NSString stringWithContentsOfFile:@"documents/kyoto.txt"
                                              encoding:NSUTF8StringEncoding error:NULL];
  CHECK(initial.length && [initial isEqual:area.stringValue]);
  CHECK([area.accessibilityRole isEqual:NSAccessibilityTextAreaRole]);
  CHECK([screen.window makeFirstResponder:area]);
  [buffer move:4 extend:NO];
  [buffer move:1 extend:YES];
  [area refresh];
  NSRange implicit = NSMakeRange(NSNotFound, 0);
  [area setMarkedText:@"に" selectedRange:NSMakeRange(1, 0) replacementRange:implicit];
  [area setMarkedText:@"にほん" selectedRange:NSMakeRange(3, 0) replacementRange:implicit];
  [screen send:NXRender part:nil value:nil];
  CHECK(area.hasMarkedText && [area.stringValue hasPrefix:@"京にほん"]);
  CHECK([field(screen, 2, 0).text integerValue] == 0 && !buffer.past.count);
  [area setMarkedText:@"" selectedRange:NSMakeRange(0, 0) replacementRange:implicit];
  CHECK([area.stringValue isEqual:initial] && !area.hasMarkedText);
  CHECK(buffer.anchor == 4 && buffer.cursor == 1 && !buffer.past.count);
  [area setMarkedText:@"にほん" selectedRange:NSMakeRange(3, 0) replacementRange:implicit];
  [area insertText:@"日本" replacementRange:implicit];
  [screen flush];
  CHECK([field(screen, 2, 0).text integerValue] == 1);
  CHECK([area.stringValue hasPrefix:@"京日本"] && !area.hasMarkedText && buffer.past.count == 1);
  [area insertNewline:nil];
  [screen flush];
  CHECK([area.stringValue hasPrefix:@"京日本\n"] && buffer.past.count == 2);
  CHECK([part.text isEqual:area.stringValue] && field(screen, 4, 0).control == area);
  [area undo:nil];
  [area undo:nil];
  [screen flush];
  CHECK([area.stringValue isEqual:initial] && buffer.anchor == 4 && buffer.cursor == 1);
  [area redo:nil];
  [screen flush];
  CHECK([area.stringValue hasPrefix:@"京日本"] && buffer.future.count == 1);
  [buffer move:buffer.displayLength extend:NO];
  [area refresh];
  CHECK(buffer.scroll > 0);
  [screen send:NXClose part:nil value:nil];
  CHECK(screen.closing && !screen.parts.count && !screen.queue.count && !screen.pending.count);
  CHECK(!area.row && !area.target && !screen.owners.count);
  puts("PASS multiline, selection, scroll, synthetic IME, history, teardown");
}

// Exercise the actual delegate while deliberately keeping AppKit Space
// transitions synthetic. The startup test verifies the generated options.
static void windowOptions(NXApplication *app) {
  NXWindowSize saved = app.size;
  for (unsigned mask = 0; mask < 4; ++mask) {
    NXWindowSize spec = {720, 490, 520, 490, 820, 490, !!(mask & 1), !!(mask & 2)};
    app.size = spec;
    NXScreen *screen = [app open];
    CHECK(app.screens.count == 2 && !screen.failed && !screen.window.visible);
    NXTextArea *area = (id)field(screen, 4, 0).control;
    NXEditBuffer *buffer = area.row.buffer;
    [area insertText:@"編集" replacementRange:NSMakeRange(NSNotFound, 0)];
    [screen flush];
    [buffer move:buffer.displayLength extend:NO];
    [buffer move:buffer.displayLength - 2 extend:YES];
    [area refresh];
    NSString *text = buffer.text;
    NSUInteger anchor = buffer.anchor, cursor = buffer.cursor;
    double scroll = buffer.scroll;
    CHECK(scroll > 0 && buffer.past.count == 1);
    NSWindow *window = screen.window;
    NSRect frame = window.frame;
    if (spec.fullscreen) {
      [screen windowWillEnterFullScreen:[NSNotification notificationWithName:NSWindowWillEnterFullScreenNotification object:window]];
      CHECK(NSEqualSizes(window.contentMinSize, NSZeroSize));
      [window setContentSize:NSMakeSize(960, 700)];
      [screen windowDidExitFullScreen:[NSNotification notificationWithName:NSWindowDidExitFullScreenNotification object:window]];
    } else if (spec.resizable) {
      [window setContentSize:NSMakeSize(600, 490)];
      [window setFrame:frame display:NO];
    }
    CHECK(NSEqualRects(window.frame, frame) && !window.visible);
    CHECK(((window.styleMask & NSWindowStyleMaskResizable) != 0) == spec.resizable);
    CHECK(NSEqualSizes(window.contentMinSize, NSMakeSize(spec.minWidth, spec.minHeight)));
    CHECK(NSEqualSizes(window.contentMaxSize, NSMakeSize(spec.maxWidth, spec.maxHeight)));
    CHECK(area.row.buffer == buffer && [buffer.text isEqual:text] && buffer.past.count == 1);
    CHECK(buffer.anchor == anchor && buffer.cursor == cursor && buffer.scroll == scroll);
    [screen send:NXClose part:nil value:nil];
    CHECK(screen.closing && !screen.parts.count && !screen.owners.count && app.screens.count == 1);
  }
  app.size = saved;
  puts("PASS resizable/fullscreen x4 (simulated transitions)");
}

@interface NoteProbe : NSObject
@end
@implementation NoteProbe
+ (void)load {
  @autoreleasepool {
    [NSNotificationCenter.defaultCenter
        addObserverForName:NSApplicationDidFinishLaunchingNotification
        object:nil queue:nil usingBlock:^(NSNotification *notification) {
      (void)notification;
      dispatch_async(dispatch_get_main_queue(), ^{
        NXApplication *app = (id)NSApp.delegate;
        CHECK(app.screens.count == 1);
        windowOptions(app);
        exercise(app.screens.firstObject);
      });
    }];
  }
}
@end
