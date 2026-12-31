// Drive only the controls belonging to this hidden application. Never post
// keyboard/mouse events or request activation of a window.
@import AppKit;
@class NXRequest;
static void hold(NXRequest *);
static void aborted(NXRequest *);
#define NX_UI_READY(request) hold(request)
#define NX_UI_ABORT(request) aborted(request)
#define NX_UI_OFFSCREEN 1
#import "naxus_desktop.m"
#import "naxus_desktop_requests.m"

#define REQUIRE(test) do { if (!(test)) { \
  fprintf(stderr, "desktop-instances:%d: %s\n", __LINE__, #test); \
  exit(1); } } while (0)

static NSArray<NXPart *> *controls(NXScreen *s, NSString *side, int kind) {
  NSMutableArray *items = [NSMutableArray new];
  NSString *panel = @"";
  for (id key in s.layoutKeys) {
    NXPart *part = s.parts[key];
    if (part.kind == 1)
      panel = part.control.stringValue;
    if (part.kind == kind && [panel isEqual:side])
      [items addObject:part];
  }
  return items;
}

static void click(NXScreen *s, NSString *side, NSString *title) {
  for (NXPart *p in controls(s, side, 5)) {
    if ([p.text isEqual:title]) {
      [(id)p.control performClick:nil];
      [s flush];
      return;
    }
  }
  REQUIRE(0);
}

static NSArray *snapshot(NXScreen *s) {
  NSMutableArray *panels = [NSMutableArray new];
  NSMutableArray *values = nil;
  NSString *input = nil;
  NSUInteger empty = 0, hidden = 0;
  for (id key in s.layoutKeys) {
    NXPart *part = s.parts[key];
    NSString *text = part.control.stringValue;
    if (part.kind == 1) {
      REQUIRE(!input);
      values = [NSMutableArray new];
      [panels addObject:@[text, values]];
    } else if (part.kind == 4) {
      REQUIRE(!input && values);
      input = [text copy];
    } else if (part.kind == 2) {
      if ([text isEqual:@"左は非表示"]) { ++hidden; continue; }
      if ([text isEqual:@"該当なし"]) { ++empty; continue; }
      REQUIRE(input && [text isEqual:@(text.intValue).stringValue]);
      if (values.count)
        [values addObject:@[input, @(text.intValue)]];
      else
        [values addObjectsFromArray:@[input, @(text.intValue)]];
      input = nil;
    }
  }
  REQUIRE(!input && hidden + panels.count == 2);
  NSUInteger expected = 0, rows = 0;
  for (NSArray *panel in panels) {
    REQUIRE([panel[1] count] >= 2);
    expected += [panel[1] count] == 2;
    rows += [panel[1] count] - 2;
  }
  REQUIRE(expected == empty && s.subscriptions.count == rows);
  REQUIRE(s.owners.count == rows + panels.count + 1 && s.outputs.count == rows);
  return panels;
}

static void sample(NXScreen *s, NSUInteger index) {
  REQUIRE(!s.window.visible && !NSApp.active && !s.failed && !s.closing);
  NSData *json = [NSJSONSerialization dataWithJSONObject:snapshot(s) options:0 error:NULL];
  REQUIRE(json);
  printf("sample %lu %.*s\n", (unsigned long)index, (int)json.length, (const char *)json.bytes);
  fflush(stdout);
}

static NSMutableDictionary<NSString *, NXRequest *> *held;
static NSMutableSet<NSNumber *> *cancelled;
static NSArray *steps;
static NSUInteger indexOfStep;
static void exercise(NXScreen *s);
static void aborted(NXRequest *request) {
  REQUIRE(request && ![cancelled containsObject:@(request.number)]);
  [cancelled addObject:@(request.number)];
}

// The actual URLSession has finished reading the response. Pause only
// admission into the UI, leaving the real owner and pending entry intact.
static void hold(NXRequest *request) {
  NXScreen *s = (id)request.scope;
  if (NSProcessInfo.processInfo.environment[@"NX_ABORT_TEST"]) {
    REQUIRE([cancelled containsObject:@(request.number)]);
    REQUIRE(request.task.error.code == NSURLErrorCancelled && !request.publish);
    REQUIRE(!s.requests.count && !s.watches.count);
    [request deliver];
    REQUIRE(!s.pending.count && !s.reply);
    REQUIRE([controls(s, @"R", 4).firstObject.control.stringValue isEqual:@"大阪"]);
    [s send:NXClose part:nil value:nil];
    REQUIRE(s.closing && !s.owners.count);
    puts("cancelled in flight");
    return;
  }
  NSString *key = steps[indexOfStep][@"hold"];
  REQUIRE(key && !held[key] && request.status == 200);
  REQUIRE([request.body isEqual:[key isEqual:@"A"] ? @"1" : @"2"]);
  REQUIRE([request.task.originalRequest.URL.path isEqual:@"/test/search"]);
  REQUIRE([request.task.originalRequest.HTTPMethod isEqual:@"POST"]);
  REQUIRE(s.requests[@(request.number)] == request);
  REQUIRE(NX_UI_CALL(pendingRequest, s.deliveries, request.number, request.owner, request.generation) >= 0);
  held[key] = request;
  sample(s, indexOfStep++);
  dispatch_async(dispatch_get_main_queue(), ^{ exercise(s); });
}

static void cancelAfterWrite(NXScreen *s, NXRequest *r) {
  REQUIRE(r.task.state == NSURLSessionTaskStateRunning);
  if (r.task.countOfBytesSent == 0) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
      cancelAfterWrite(s, r);
    });
    return;
  }
  REQUIRE(r.task.countOfBytesReceived == 0 && r.publish);
  click(s, @"", @"閉じる");
  REQUIRE([cancelled containsObject:@(r.number)] && !s.requests.count && !s.watches.count);
  NXPart *other = controls(s, @"R", 4).firstObject;
  [s send:other.event part:other value:@"大阪"];
  [s flush];
}

// Standard fields use the field editor while the painted input is its
// own AppKit text client. Keep the same controls and steps in both cases.
static NSResponder<NSTextInputClient> *focusInput(NXScreen *s, NSControl *field) {
  REQUIRE(field && [s.window makeFirstResponder:field]);
  NSResponder *client = s.window.firstResponder;
  NSString *stage = NSProcessInfo.processInfo.environment[@"NX_UI_PAINT_STAGE"];
  if ([stage isEqual:@"4"]) {
    REQUIRE(s.canvas.stage == 4);
    REQUIRE([field isKindOfClass:NXLineInput.class] && client == field);
  } else {
    REQUIRE([stage isEqual:@"0"] && !s.canvas);
    REQUIRE([field isKindOfClass:NXInput.class] && client == field.currentEditor);
    REQUIRE([client isKindOfClass:NXFieldEditor.class]);
  }
  REQUIRE([client conformsToProtocol:@protocol(NSTextInputClient)]);
  return (id)client;
}

static void exercise(NXScreen *s) {
  static NSArray<NXPart *> *before;
  static NSControl *selected;
  static NSResponder<NSTextInputClient> *selection;
  static NXPart *stale, *removed;
  static NSNumber *generation;
  static NXWatch *queued;
  static NXBinding *subscriber;
  while (indexOfStep < steps.count) {
    NSDictionary *step = steps[indexOfStep];
    @autoreleasepool {
      NSString *side = step[@"side"], *op = step[@"op"];
      NSArray<NXPart *> *inputs = controls(s, side, 4);
      if ([op isEqual:@"edit"] || [op isEqual:@"pick"]) {
        NSUInteger target = [op isEqual:@"edit"] ? 0 : [step[@"row"] unsignedIntegerValue] + 1;
        NSResponder<NSTextInputClient> *field = focusInput(s, inputs[target].control);
        [field selectAll:nil];
        [field insertText:step[@"value"] replacementRange:NSMakeRange(NSNotFound, 0)];
        [s flush];
      } else if ([op isEqual:@"select"]) {
        before = inputs;
        selected = nil;
        NSArray *range = step[@"selection"];
        for (NXPart *part in inputs) {
          if (part != inputs.firstObject && [part.control.stringValue isEqual:range[0]])
            selected = part.control;
        }
        selection = focusInput(s, selected);
        NSUInteger start = [range[1] unsignedIntegerValue];
        [selection moveToBeginningOfLine:nil];
        for (NSUInteger i = 0; i < start; ++i)
          [selection moveRight:nil];
        for (NSUInteger i = start; i < [range[2] unsignedIntegerValue]; ++i)
          [selection moveRightAndModifySelection:nil];
      } else if (step[@"hold"]) {
        NSUInteger prior = s.issued;
        click(s, side, step[@"title"]);
        REQUIRE(s.issued == (int)prior + 1 && s.requests.count == 1 && s.watches.count == 1);
        if (NSProcessInfo.processInfo.environment[@"NX_ABORT_TEST"])
          cancelAfterWrite(s, s.requests[@(s.issued)]);
        return;
      } else if (step[@"reply"]) {
        NSString *key = step[@"reply"];
        NXRequest *r = held[key];
        REQUIRE(r);
        if ([op isEqual:@"recreateAtDelivery"]) {
          REQUIRE(s.owners[@(r.owner)].longLongValue == r.generation);
          REQUIRE(s.requests[@(r.number)] == r && s.watches.count == 1);
          click(s, @"", @"閉じる");
          click(s, @"", @"開く");
          REQUIRE(s.owners[@(r.owner)].longLongValue != r.generation);
        }
        BOOL aborted = [cancelled containsObject:@(r.number)];
        REQUIRE(aborted == (s.requests[@(r.number)] == nil));
        if (aborted)
          REQUIRE(!r.publish && !r.closeSource);
        [r deliver];
        [s flush];
        REQUIRE(!s.requests[@(r.number)] && !s.reply);
        REQUIRE(!ui_status(s, r.number, NULL));
        [r deliver]; // a duplicate OS callback must be inert
        [s flush];
        [held removeObjectForKey:key];
      } else if (![op isEqual:@"mount"]) {
        if ([op isEqual:@"close"]) {
          stale = controls(s, @"L", 4).firstObject;
          generation = stale.generation;
          queued = s.watches.firstObject;
          if (queued)
            REQUIRE(queued.owner == stale.owner && queued.ticket);
          int row = controls(s, @"L", 4)[1].owner;
          for (NXBinding *b in s.subscriptions)
            if (b.owner == row)
              subscriber = b;
          REQUIRE(subscriber && subscriber.owner == row);
        }
        BOOL deleting = [op isEqual:@"drop"] || [op isEqual:@"clear"];
        if (deleting) {
          REQUIRE(inputs.count > 1);
          removed = inputs.lastObject;
        }
        click(s, side, step[@"title"]);
        if (deleting) {
          REQUIRE(![s.owners[@(removed.owner)] isEqual:removed.generation]);
          REQUIRE(![s.pending containsObject:@(removed.owner)]);
        }
        if ([op isEqual:@"restore"]) {
          NXPart *added = controls(s, side, 4).lastObject;
          REQUIRE(removed && added && added.control != removed.control);
          REQUIRE([added.control.stringValue isEqual:@"東京"]);
          REQUIRE(![added.generation isEqual:removed.generation]);
          [s send:removed.event part:removed value:@"stale row"];
          [s flush];
          removed = nil;
        }
        if ([op isEqual:@"close"]) {
          REQUIRE(!s.owners[@(stale.owner)] && ![s.pending containsObject:@(stale.owner)]);
          REQUIRE(!s.watches.count && (!queued || !queued.ticket));
          REQUIRE(![s.subscriptions containsObject:subscriber]);
        }
        if ([op isEqual:@"open"]) {
          NXPart *fresh = controls(s, @"L", 4).firstObject;
          REQUIRE(fresh && fresh.control != stale.control && ![generation isEqual:fresh.generation]);
          // Enter the real delivery paths with handles captured before
          // disconnect. A later mount may already occupy the same slots.
          NSUInteger pending = s.pending.count;
          if (queued) {
            NXUIFailure failure = {0};
            nxReceive((__bridge void *)queued, 1, &failure);
            REQUIRE(!failure.raised);
          }
          deliver(s, subscriber, 0, NULL);
          [s send:stale.event part:stale value:@"stale"];
          REQUIRE(s.pending.count == pending);
          [s flush];
        }
        if ([op isEqual:@"reverse"]) {
          NSArray<NXPart *> *now = controls(s, side, 4);
          REQUIRE(before.count == 3 && now.count == 3);
          REQUIRE(now[1].control == before[2].control && now[2].control == before[1].control);
          REQUIRE([now[1].generation isEqual:before[2].generation]);
        }
      }
      if (step[@"selection"]) {
        NSArray *range = step[@"selection"];
        REQUIRE(selected && selection && s.window.firstResponder == selection);
        REQUIRE(selected == (id)selection || selected.currentEditor == (id)selection);
        REQUIRE([selected.stringValue isEqual:range[0]]);
        REQUIRE(selection.selectedRange.location == [range[1] unsignedIntegerValue]);
        REQUIRE(NSMaxRange(selection.selectedRange) == [range[2] unsignedIntegerValue]);
      }
      sample(s, indexOfStep++);
    }
  }
  REQUIRE(!held.count && !s.requests.count);
  NSUInteger expected = 0;
  for (NSDictionary *step in steps)
    if ([step[@"reply"] isEqual:@"A"] && s.issued == 2)
      ++expected;
  REQUIRE(cancelled.count == expected);
  [s send:NXClose part:nil value:nil];
  REQUIRE(s.closing && !s.parts.count && !s.owners.count && !s.pending.count && !s.queue.count);
  REQUIRE(!s.subscriptions.count && !s.watches.count && !s.outputs.count && !s.scheduled);
  puts("closed");
}

@interface InstanceProbe : NSObject
@end
@implementation InstanceProbe
+ (void)load {
  @autoreleasepool {
    [NSNotificationCenter.defaultCenter
      addObserverForName:NSApplicationDidFinishLaunchingNotification
                  object:nil queue:nil usingBlock:^(NSNotification *note) {
        (void)note;
        dispatch_async(dispatch_get_main_queue(), ^{
          NXApplication *app = (id)NSApp.delegate;
          REQUIRE(app.screens.count == 1);
          NSData *data = [NSData dataWithContentsOfFile:NSProcessInfo.processInfo.environment[@"NX_STEPS"]];
          steps = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
          REQUIRE(steps.count);
          held = [NSMutableDictionary new];
          cancelled = [NSMutableSet new];
          exercise(app.screens.firstObject);
        });
      }];
  }
}
@end
