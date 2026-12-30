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
        exercise(app.screens.firstObject);
      });
    }];
  }
}
@end
