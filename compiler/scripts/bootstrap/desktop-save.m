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

// Replace only the modal responses for this test. Stat, editor, IO and
// the application's decisions are the same objects as the ordinary build.
#define nx_desktop_pick real_pick
#define nx_desktop_confirm real_confirm
#import "naxus_desktop_panels.m"
#undef nx_desktop_pick
#undef nx_desktop_confirm
static NSString *picked;
static int answer;
static int confirmations;
void *nx_desktop_pick(int writing, const char *current) {
  (void)writing;
  (void)current;
  return nxPanelValue(picked, 0);
}
int nx_desktop_confirm(void) {
  ++confirmations;
  return answer;
}

static void click(NXScreen *screen, NSString *label) {
  for (NXPart *part in screen.parts.allValues) {
    if (part.kind == 5 && [part.text isEqual:label]) {
      [screen send:part.event part:part value:@""];
      [screen flush];
      CHECK(!screen.failed);
      return;
    }
  }
  CHECK(0);
}
static NSData *bytes(NSString *path) {
  return [NSData dataWithContentsOfFile:path];
}
#import "naxus_directory.h"
#include <signal.h>
#include <sys/resource.h>

static void requestEnd(NXScreen *screen, int event) {
  NXApplication *app = (id)NSApp.delegate;
  CHECK(app.screens.count == 1 && app.screens.firstObject == screen);
  if (event == NXClose) {
    CHECK(![screen windowShouldClose:screen.window]);
  } else {
    CHECK(event == NXQuit && [app applicationShouldTerminate:NSApp] == NSTerminateCancel);
  }
  [screen flush];
  CHECK(!screen.failed);
}

static void interruptedWrite(NXScreen *screen, NSString *path, NSData *original, NSString *text, int event) {
  // Affect only the hidden test process. A short file limit exercises the
  // real temporary-file and rename path, including cleanup after a partial write.
  struct rlimit saved;
  CHECK(getrlimit(RLIMIT_FSIZE, &saved) == 0 && saved.rlim_cur > 8);
  struct rlimit limited = saved;
  limited.rlim_cur = 8;
  struct sigaction previous, ignore = {0};
  ignore.sa_handler = SIG_IGN;
  CHECK(sigaction(SIGXFSZ, &ignore, &previous) == 0);
  NSFileManager *fm = NSFileManager.defaultManager;
  NSString *folder = path.stringByDeletingLastPathComponent;
  NSSet *before = [NSSet setWithArray:[fm contentsOfDirectoryAtPath:folder error:NULL]];
  CHECK(setrlimit(RLIMIT_FSIZE, &limited) == 0);
  @try {
    if (event)
      requestEnd(screen, event);
    else
      click(screen, @"保存");
  } @finally {
    CHECK(setrlimit(RLIMIT_FSIZE, &saved) == 0);
    CHECK(sigaction(SIGXFSZ, &previous, NULL) == 0);
  }
  NSSet *after = [NSSet setWithArray:[fm contentsOfDirectoryAtPath:folder error:NULL]];
  CHECK([before isEqual:after] && [bytes(path) isEqual:original]);
  CHECK([field(screen, 2, 0).text hasPrefix:@"保存できません"]);
  CHECK([field(screen, 4, 1).text isEqual:text]);
}

static void closeEdited(NXScreen *screen, NSString *path, NSData *original, NSString *edited,
                        NXTextArea *area, int event) {
  NXEditBuffer *buffer = area.row.buffer;
  NSUInteger cursor = buffer.cursor;
  CHECK([field(screen, 2, 0).text isEqual:@"未保存"]);
  answer = 2;
  [area setMarkedText:@"へん" selectedRange:NSMakeRange(2, 0) replacementRange:NSMakeRange(NSNotFound, 0)];
  requestEnd(screen, event);
  CHECK(!screen.closing && area.hasMarkedText && !confirmations);
  [area cancelComposition];
  answer = 0;
  requestEnd(screen, event);
  CHECK(!screen.closing && confirmations == 1 && screen.directories.count == 1);
  CHECK([area.stringValue isEqual:edited] && [bytes(path) isEqual:original]);
  CHECK(buffer.cursor == cursor && buffer.past.count == 1);
  answer = 1;
  interruptedWrite(screen, path, original, edited, event);
  CHECK(!screen.closing && confirmations == 2 && buffer.cursor == cursor && buffer.past.count == 1);
  [area insertText:@"復旧" replacementRange:NSMakeRange(NSNotFound, 0)];
  [screen flush];
  CHECK([area.stringValue isEqual:[edited stringByAppendingString:@"復旧"]]);
  requestEnd(screen, event);
  NSMutableData *saved = [NSMutableData dataWithData:original];
  [saved appendData:[@"追記復旧" dataUsingEncoding:NSUTF8StringEncoding]];
  CHECK([bytes(path) isEqual:saved] && confirmations == 3);
  CHECK(screen.closing && !screen.window && !screen.parts.count && !screen.pending.count);
  CHECK(!screen.watches.count && !screen.directories.count && !buffer.document);
  puts("PASS close guard: composition, cancel, failed write, edit, saved before teardown");
}

static void exercise(NXScreen *screen) {
  CHECK(!screen.window.visible && !NSApp.active && !screen.failed);
  NSString *path = @"documents/kyoto.txt";
  NSString *target = @"documents/copy.txt";
  NXPart *p = field(screen, 4, 1);
  NXTextArea *area = (id)p.control;
  CHECK([area isKindOfClass:NXTextArea.class]);
  NSData *original = bytes(path);
  NSString *before = area.stringValue;
  NSRange implicit = NSMakeRange(NSNotFound, 0);
  if (getenv("NX_END") && strcmp(getenv("NX_END"), "untitled") == 0) {
    CHECK(!original && !before.length && [field(screen, 2, 0).text isEqual:@"変更なし"]);
    [area insertText:@"新規" replacementRange:implicit];
    [screen flush];
    picked = nil;
    answer = 1;
    requestEnd(screen, NXQuit);
    CHECK(!screen.closing && confirmations == 1 && area.row.buffer.past.count == 1);
    CHECK([area.stringValue isEqual:@"新規"] && !bytes(path));
    CHECK([field(screen, 2, 0).text isEqual:@"保存を取り消しました"]);
    [area insertText:@"文書" replacementRange:implicit];
    [screen flush];
    picked = @"documents/new.txt";
    requestEnd(screen, NXClose);
    CHECK(screen.closing && confirmations == 2 && !bytes(path));
    CHECK([bytes(picked) isEqual:[@"新規文書" dataUsingEncoding:NSUTF8StringEncoding]]);
    puts("PASS save panel cancelled on quit, edited and saved on close");
    return;
  }
  CHECK([before hasPrefix:@"京都"]);
  [area.row.buffer move:before.length extend:NO];
  [area insertText:@"追記" replacementRange:implicit];
  [screen flush];
  NSString *edited = [before stringByAppendingString:@"追記"];
  CHECK([edited isEqual:area.stringValue]);
  NSUInteger cursor = area.row.buffer.cursor;
  if (getenv("NX_END")) {
    if (strcmp(getenv("NX_END"), "error") == 0) {
      CHECK(![screen windowShouldClose:screen.window]);
      CHECK(screen.cancelled && !screen.failed && !screen.closing);
      CHECK(screen.directories.count == 1 && [area.stringValue isEqual:edited]);
      CHECK(area.row.buffer.cursor == cursor && area.row.buffer.past.count == 1);
      CHECK([@"yes" writeToFile:@"permit" atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
      requestEnd(screen, NXQuit);
      CHECK(screen.closing && !screen.directories.count && !screen.parts.count);
      puts("PASS error veto and retry");
      return;
    }
    closeEdited(screen, path, original, edited, area, strcmp(getenv("NX_END"), "quit") == 0 ? NXQuit : NXClose);
    return;
  }
  interruptedWrite(screen, path, original, edited, 0);
  CHECK(area.row.buffer.cursor == cursor && area.row.buffer.anchor == cursor);
  CHECK(area.row.buffer.past.count == 1 && !area.row.buffer.future.count);
  picked = nil;
  click(screen, @"別名で保存");
  CHECK([field(screen, 2, 0).text isEqual:@"保存を取り消しました"]);
  CHECK([bytes(path) isEqual:original] && [area.stringValue isEqual:edited]);
  picked = @"documents/absent/copy.txt";
  click(screen, @"別名で保存");
  CHECK([field(screen, 2, 0).text hasPrefix:@"保存できません"]);
  CHECK(!bytes(picked) && [bytes(path) isEqual:original] && [area.stringValue isEqual:edited]);
  CHECK(area.row.buffer.past.count == 1);
  answer = 0;
  click(screen, @"再読込");
  CHECK(confirmations == 1 && [area.stringValue isEqual:edited]);
  // Even an explicit discard is provisional until the next read succeeds.
  answer = 2;
  picked = @"documents/missing.txt";
  click(screen, @"開く");
  CHECK(confirmations == 2 && [field(screen, 2, 0).text isEqual:@"開けません"]);
  CHECK([area.stringValue isEqual:edited] && area.row.buffer.past.count == 1);
  CHECK(area.row.buffer.cursor == cursor && [bytes(path) isEqual:original]);
  [area undo:nil];
  [screen flush];
  CHECK([area.stringValue isEqual:before] && [field(screen, 2, 0).text isEqual:@"変更なし"]);
  [area redo:nil];
  [screen flush];
  CHECK([area.stringValue isEqual:edited] && [field(screen, 2, 0).text isEqual:@"未保存"]);
  [area.row.buffer move:edited.length extend:NO];
  [area insertText:@"再編集" replacementRange:implicit];
  [screen flush];
  picked = target;
  click(screen, @"別名で保存");
  NSString *saved = [edited stringByAppendingString:@"再編集"];
  CHECK([field(screen, 2, 0).text isEqual:@"保存しました"]);
  CHECK([bytes(path) isEqual:original] && [area.stringValue isEqual:saved]);
  NSMutableData *expected = [NSMutableData dataWithData:original];
  [expected appendData:[@"追記再編集" dataUsingEncoding:NSUTF8StringEncoding]];
  CHECK([bytes(target) isEqual:expected]);
  click(screen, @"再読込");
  CHECK(confirmations == 2 && [area.stringValue isEqual:saved]);
  CHECK(!area.row.buffer.past.count && !area.row.buffer.future.count);
  [area insertText:@"追加" replacementRange:implicit];
  [screen flush];
  NSString *pending = area.stringValue;
  NSData *external = [@"別の本文" dataUsingEncoding:NSUTF8StringEncoding];
  CHECK([external writeToFile:target atomically:YES]);
  click(screen, @"保存");
  CHECK([field(screen, 2, 0).text hasPrefix:@"原本が変わりました"]);
  CHECK([bytes(target) isEqual:external] && [area.stringValue isEqual:pending]);
  picked = [NSURL fileURLWithPath:target].path;
  click(screen, @"別名で保存");
  CHECK([field(screen, 2, 0).text hasPrefix:@"原本が変わりました"]);
  CHECK([bytes(target) isEqual:external] && [area.stringValue isEqual:pending]);
  answer = 1;
  click(screen, @"再読込");
  CHECK(confirmations == 3 && [area.stringValue isEqual:pending]);
  answer = 2;
  click(screen, @"再読込");
  CHECK(confirmations == 4 && [area.stringValue isEqual:@"別の本文"]);
  CHECK(!area.row.buffer.past.count && !area.row.buffer.future.count);
  // A fresh save with no picker must still use the newly loaded path.
  [area.row.buffer move:0 extend:NO];
  [area insertText:@"復旧" replacementRange:implicit];
  [screen flush];
  click(screen, @"保存");
  CHECK([bytes(target) isEqual:[@"復旧別の本文" dataUsingEncoding:NSUTF8StringEncoding]]);
  CHECK([bytes(path) isEqual:original]);
  click(screen, @"再読込");
  CHECK(confirmations == 4 && [area.stringValue isEqual:@"復旧別の本文"]);
  requestEnd(screen, NXClose);
  CHECK(confirmations == 4);
  CHECK(screen.closing && !screen.parts.count && !screen.queue.count && !screen.pending.count);
  puts("PASS save cancellation, failure, retry, BOM, external change, reload");
}

static void split(NXScreen *s) {
  CHECK(!s.window.visible && !NSApp.active && !s.failed);
  NXPart *first = field(s, 4, 1), *second = field(s, 4, 2);
  NXTextArea *left = (id)first.control, *right = (id)second.control;
  CHECK(left && right && left != right && first.event != second.event);
  CHECK(left.window == s.window && right.window == s.window && field(s, 4, 0).control.window == s.window);
  NXEditBuffer *a = left.row.buffer, *b = right.row.buffer;
  CHECK(a != b && a.document && a.document == b.document);
  NSString *initial = a.text;
  [a move:0 extend:NO];
  [b move:12 extend:NO];
  [b move:7 extend:YES];
  b.scroll = 42;
  [right refreshViewport];
  double viewport = b.scroll;
  CHECK(viewport > 0);
  NSRange implicit = NSMakeRange(NSNotFound, 0);
  [left setMarkedText:@"か" selectedRange:NSMakeRange(1, 0) replacementRange:implicit];
  CHECK(left.hasMarkedText && [b.text isEqual:initial]);
  click(s, @"osaka.txt");
  CHECK(left.hasMarkedText && [b.text isEqual:initial] && !b.past.count);
  [right insertText:@"旧" replacementRange:implicit];
  CHECK(!b.past.count && [b.text isEqual:initial]);
  [left togglePane:nil];
  CHECK(first.control == left);
  [left insertText:@"書" replacementRange:implicit];
  [s flush];
  CHECK([a.text hasPrefix:@"書"] && [a.text isEqual:b.text] && b.past.count == 1);
  CHECK(b.anchor == 13 && b.cursor == 8 && b.scroll == viewport);
  [right undo:nil];
  [s flush];
  CHECK([a.text isEqual:initial] && [a.text isEqual:b.text]);
  CHECK(b.anchor == 12 && b.cursor == 7 && a.future.count == 1);
  [left redo:nil];
  [s flush];
  CHECK([a.text hasPrefix:@"書"] && [a.text isEqual:b.text]);
  b.scroll = viewport;
  [right refreshViewport];
  NSUInteger stamp = second.connection;
  s.delivering = YES;
  [s send:second.event part:second value:@"旧配送"];
  [right togglePane:nil];
  NXTextArea *detached = (id)second.control;
  CHECK(detached != right && detached.row.buffer == b && !right.target && !right.row);
  CHECK(detached.window && detached.window != s.window && !detached.window.visible);
  CHECK(detached.window.delegate == s && second.connection != stamp && ![s.focusOrder containsObject:detached]);
  CHECK(b.anchor == 13 && b.cursor == 8 && b.scroll == viewport);
  s.delivering = NO;
  [s send:NXRender part:nil value:nil];
  [s flush];
  [right insertText:@"旧入力" replacementRange:implicit];
  [s flush];
  CHECK(!s.queue.count && b.past.count == 1 && [b.text isEqual:first.text]);
  CHECK([first.text isEqual:second.text] && [first.text hasPrefix:@"書"]);
  [detached insertText:@"別" replacementRange:implicit];
  [s flush];
  CHECK(b.past.count == 2 && [a.text isEqual:b.text] && [b.text containsString:@"別"]);
  NSUInteger cursor = b.cursor;
  double offset = b.scroll;
  stamp = second.connection;
  s.delivering = YES;
  [s send:second.event part:second value:@"旧通知"];
  CHECK(![s windowShouldClose:detached.window]);
  s.delivering = NO;
  [s send:NXRender part:nil value:nil];
  [s flush];
  NXTextArea *joined = (id)second.control;
  CHECK(joined != detached && !detached.target && !detached.row && !second.auxiliary);
  CHECK(joined.window == s.window && [s.focusOrder containsObject:joined]);
  CHECK(second.connection != stamp && joined.row.buffer == b && b.cursor == cursor && b.scroll == offset);
  [detached insertText:@"旧入力" replacementRange:implicit];
  [s flush];
  CHECK(b.past.count == 2 && [b.text isEqual:first.text]);
  [joined insertText:@"結" replacementRange:implicit];
  [s flush];
  CHECK(b.past.count == 3 && [a.text isEqual:b.text] && [b.text containsString:@"結"]);
  [joined undo:nil];
  [s flush];
  CHECK(b.past.count == 2 && [a.text isEqual:b.text] && ![b.text containsString:@"結"]);
  [joined togglePane:nil];
  CHECK(second.auxiliary && second.auxiliary.delegate == s);
}

static NXPart *button(NXScreen *s, NSString *name) {
  for (NXPart *p in s.parts.allValues)
    if (p.kind == 5 && [p.text isEqual:name])
      return p;
  return nil;
}

// The last directory delivery and the observer can share an AppKit
// autorelease pool. Check the actual objects after ui_run drains it, in
// addition to checking the disconnected state synchronously on close.
static __weak NXEditJournal *journal;
static __weak NXEditBuffer *paneA;
static __weak NXEditBuffer *paneB;
static __weak NXScreen *screenAfterClose;
static BOOL closed;
static void released(void) {
  if (!closed || journal || paneA || paneB || screenAfterClose || NSApp.delegate) {
    fprintf(stderr, "teardown: closed=%d journal=%d panes=%d,%d screen=%d delegate=%d\n",
            closed, !!journal, !!paneA, !!paneB, !!screenAfterClose, !!NSApp.delegate);
    _Exit(1);
  }
  puts("PASS async list, switch, shared undo, pane generation, stale deliveries=0, teardown");
}

static void updated(NXScreen *s, NXPart *obsolete, NXPart *kept, int remaining) {
  @autoreleasepool {
    [s flush];
    if (!button(s, @"osaka-new.txt")) {
      CHECK(remaining > 0 && !s.failed);
      dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20000000), dispatch_get_main_queue(), ^{
        updated(s, obsolete, kept, remaining - 1);
      });
      return;
    }
  }
  __weak NSWindow *window;
  __weak id watch;
  @autoreleasepool {
    NXPart *term = field(s, 4, 0);
    CHECK([term.text isEqual:@"osa"] && !button(s, @"kyoto.txt"));
    CHECK(kept == button(s, @"osaka.txt"));
    NXTextArea *area = (id)field(s, 4, 1).control;
    CHECK(area.hasMarkedText && [area.stringValue hasPrefix:@"おお"]);
    CHECK([field(s, 4, 2).text isEqual:@"大阪"]);
    [area cancelComposition];
    CHECK([area.stringValue isEqual:@"大阪"]);
    [s send:term.event part:term value:@""];
    [s flush];
    NXPart *current = button(s, @"kyoto.txt");
    CHECK(current && obsolete != current && !obsolete.control.target);
    [s send:obsolete.event part:obsolete value:@""];
    [s flush];
    CHECK([field(s, 4, 1).text isEqual:@"大阪"]);
    click(s, @"kyoto.txt");
    CHECK([field(s, 4, 1).text hasPrefix:@"京都"]);
    int beforeMove = confirmations;
    split(s);
    CHECK(confirmations == beforeMove);
    NXEditBuffer *left = ((NXTextArea *)field(s, 4, 1).control).row.buffer;
    NXEditBuffer *right = ((NXTextArea *)field(s, 4, 2).control).row.buffer;
    paneA = left;
    paneB = right;
    journal = left.document;
    screenAfterClose = s;
    CHECK(journal && right.document == journal && left != right);
    window = field(s, 4, 2).auxiliary;
    watch = s.directories.firstObject;
    // Queue a genuine read immediately before teardown. Its delivery takes
    // the main queue and therefore cannot run until after disconnection.
    [(NXDirectory *)[watch valueForKey:@"directory"] refresh];
    requestEnd(s, NXQuit);
    CHECK(confirmations == beforeMove + 1);
    CHECK(s.closing && !s.parts.count && !s.queue.count && !s.pending.count);
    CHECK(!left.document && !right.document && !left.text.length && !right.text.length);
    CHECK(!left.past.count && !right.past.count && !left.future.count && !right.future.count);
    CHECK(!s.owners.count && !s.watches.count && !s.directories.count && !s.journals.count);
  }
  CHECK(!window.delegate);
  CHECK(!watch);
  CHECK(!journal);
  closed = YES;
}

static void catalogue(NXScreen *s, int remaining) {
  @autoreleasepool {
    [s flush];
    if (!button(s, @"kyoto.txt")) {
      CHECK(remaining > 0 && !s.failed);
      dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20000000), dispatch_get_main_queue(), ^{
        catalogue(s, remaining - 1);
      });
      return;
    }
    CHECK(s.directories.count == 1 && s.watches.count == 1);
    NXPart *term = field(s, 4, 0);
    CHECK(!button(s, @"z2.txt"));
    click(s, @"次へ");
    CHECK(!button(s, @"kyoto.txt") && button(s, @"z2.txt"));
    click(s, @"前へ");
    CHECK(button(s, @"kyoto.txt") && !button(s, @"z2.txt"));
    CHECK(NSWidth(field(s, 4, 1).control.bounds) > 300 && NSWidth(field(s, 4, 2).control.bounds) > 300);
    NXPart *obsolete = button(s, @"kyoto.txt"), *kept = button(s, @"osaka.txt");
    CHECK(obsolete.control.window == s.window && kept && !button(s, @"ignored.md"));
    CHECK(!button(s, @"osaka-new.txt"));
    CHECK([@"新規" writeToFile:@"documents/osaka-new.txt" atomically:YES
                    encoding:NSUTF8StringEncoding error:NULL]);
    NXDirectory *directory = [(id)s.directories.firstObject valueForKey:@"directory"];
    CHECK(directory);
    [directory refresh];
    [s send:term.event part:term value:@"osa"];
    [s flush];
    CHECK(!button(s, @"kyoto.txt") && button(s, @"osaka.txt"));
    click(s, @"osaka.txt");
    CHECK([field(s, 4, 1).text isEqual:@"大阪"] && [term.text isEqual:@"osa"]);
    NXTextArea *area = (id)field(s, 4, 1).control;
    [area setMarkedText:@"おお" selectedRange:NSMakeRange(2, 0) replacementRange:NSMakeRange(NSNotFound, 0)];
    CHECK(area.hasMarkedText && !button(s, @"osaka-new.txt"));
    dispatch_async(dispatch_get_main_queue(), ^{ updated(s, obsolete, kept, 150); });
  }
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
        if (getenv("NX_SPLIT")) {
          CHECK(atexit(released) == 0);
          answer = 2;
          catalogue(app.screens.firstObject, 150);
        } else {
          exercise(app.screens.firstObject);
        }
      });
    }];
  }
}
@end
