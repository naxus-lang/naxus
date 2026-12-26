// Private macOS adapter for the SDK's Phase 1 desktop code generator.
@import AppKit;
#import "naxus_desktop_store.h"

@interface NXPart : NSObject
@property(strong) NSMutableDictionary<NSString *, NSNumber *> *style;
@property int owner, event, kind;
@property(strong) NSNumber *generation;
@property(strong) id key;
@property(copy) NSString *text, *attribute;
@property(strong) NSControl *control;
@property(strong) NSView *viewport;
@end
@implementation NXPart
@end

// AppKit can end a selection replacement with setMarkedText:@""
// without sending a text change. Reconcile at the outermost IME call,
// after the field editor has decided what text survived cancellation.
@interface NXFieldEditor : NSTextView
@property(strong) NSUndoManager *history;
@property(copy) NSString *beforeInput;
@property NSUInteger inputDepth;
@property(copy) void (^committed)(NXFieldEditor *);
@end

@implementation NXFieldEditor
// NSTextView registers range-based undo operations against its text storage.
// Never replay those operations on another control's text.
- (NSUndoManager *)undoManager {
  // AppKit reloads text when focus returns. Expose the manager only
  // while editing, so that reload cannot clear this field's history.
  if (self.window.firstResponder != self)
    return nil;
  if (!_history)
    _history = [NSUndoManager new];
  return _history;
}
- (void)resetHistory {
  [self breakUndoCoalescing];
  [_history removeAllActions];
}
// AppKit normally routes undo/redo to the window. Keep both actions on
// the field editor so marked text is protected by the same validation.
- (void)applyHistory:(BOOL)redo {
  NSUndoManager *manager = self.undoManager;
  if (self.inputDepth || self.hasMarkedText || !(redo ? manager.canRedo : manager.canUndo))
    return;
  // A single undo group can include a cancelled composition followed by
  // a deletion. Publish only the final string, never the transient edits.
  self.beforeInput = self.string;
  ++self.inputDepth;
  @try {
    if (redo)
      [manager redo];
    else {
      [self breakUndoCoalescing];
      [manager undo];
    }
  } @finally {
    [self finishInput];
  }
}
- (void)undo:(id)sender {
  (void)sender;
  [self applyHistory:NO];
}
- (void)redo:(id)sender {
  (void)sender;
  [self applyHistory:YES];
}
- (BOOL)validateMenuItem:(NSMenuItem *)item {
  if (self.hasMarkedText && (item.action == @selector(selectAll:) ||
      item.action == @selector(cut:) || item.action == @selector(copy:) ||
      item.action == @selector(paste:) || item.action == @selector(undo:) ||
      item.action == @selector(redo:)))
    return NO;
  if (item.action == @selector(undo:))
    return self.undoManager.canUndo;
  if (item.action == @selector(redo:))
    return self.undoManager.canRedo;
  return [super validateMenuItem:item];
}
- (void)finishInput {
  if (--self.inputDepth || self.hasMarkedText || !self.beforeInput)
    return;
  NSString *previous = self.beforeInput;
  self.beforeInput = nil;
  if (![previous isEqual:self.string] && self.committed)
    self.committed(self);
}
- (void)setMarkedText:(id)value selectedRange:(NSRange)selection
     replacementRange:(NSRange)replacement {
  if (!self.hasMarkedText && !self.inputDepth)
    self.beforeInput = self.string;
  ++self.inputDepth;
  @try {
    [super setMarkedText:value selectedRange:selection replacementRange:replacement];
  } @finally {
    [self finishInput];
  }
}
- (void)insertText:(id)value replacementRange:(NSRange)replacement {
  ++self.inputDepth;
  @try {
    [super insertText:value replacementRange:replacement];
  } @finally {
    [self finishInput];
  }
}
- (void)unmarkText {
  ++self.inputDepth;
  @try {
    [super unmarkText];
  } @finally {
    [self finishInput];
  }
}
@end

// Both editors own their transient state. A model write never emits input.
@protocol NXEditing
- (BOOL)applyModel:(NSString *)text;
- (void)disconnectInput;
@end

@interface NXInput : NSTextField <NSDraggingDestination, NXEditing>
@property(strong) NXFieldEditor *inputEditor;
@property(nonatomic) BOOL dropTarget;
@end

@implementation NXInput
- (BOOL)applyModel:(NSString *)text {
  NSTextView *editor = (id)self.currentEditor;
  if (editor.hasMarkedText)
    return NO;
  [self.inputEditor resetHistory];
  self.stringValue = text;
  if (editor && ![editor.string isEqual:text])
    editor.string = text;
  return YES;
}
- (void)disconnectInput {
  [self unregisterDraggedTypes];
  self.dropTarget = NO;
  NXFieldEditor *editor = self.inputEditor;
  editor.committed = nil;
  editor.beforeInput = nil;
  // Keep the editor lookup valid while AppKit ends this editing session.
  if (self.currentEditor) {
    [self.window makeFirstResponder:nil];
    [self.window endEditingFor:nil];
  }
  self.delegate = nil;
  self.stringValue = @"";
  editor.string = @"";
  [editor resetHistory];
  self.inputEditor = nil;
}
- (void)setDropTarget:(BOOL)flag {
  if (_dropTarget != flag) {
    _dropTarget = flag;
    self.needsDisplay = YES;
  }
}
- (void)drawRect:(NSRect)dirty {
  [super drawRect:dirty];
  if (self.dropTarget) {
    [NSColor.controlAccentColor setStroke];
    NSBezierPath *border = [NSBezierPath bezierPathWithRoundedRect:NSInsetRect(self.bounds, 1, 1)
                                                           xRadius:3 yRadius:3];
    border.lineWidth = 2;
    [border stroke];
  }
}

// The active editor keeps AppKit's normal selection drag. Accept only a
// local copy into a different, visible input, without focusing it on hover.
- (BOOL)canCopyFrom:(id<NSDraggingInfo>)info {
  if (!self.window || info.draggingDestinationWindow != self.window ||
      !self.enabled || !self.editable || self.currentEditor ||
      !(info.draggingSourceOperationMask & NSDragOperationCopy))
    return NO;
  NXFieldEditor *source = info.draggingSource;
  if (![source isKindOfClass:NXFieldEditor.class] ||
      source != self.window.firstResponder || source.window != self.window ||
      source.hasMarkedText || !source.selectedRange.length)
    return NO;
  NSPoint point = [self convertPoint:info.draggingLocation fromView:nil];
  return NSPointInRect(point, self.visibleRect) &&
         [info.draggingPasteboard availableTypeFromArray:@[NSPasteboardTypeString]] != nil;
}
- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)info {
  self.dropTarget = [self canCopyFrom:info];
  return self.dropTarget ? NSDragOperationCopy : NSDragOperationNone;
}
- (NSDragOperation)draggingUpdated:(id<NSDraggingInfo>)info {
  return [self draggingEntered:info];
}
- (void)draggingExited:(id<NSDraggingInfo>)info {
  self.dropTarget = NO;
}
- (void)draggingEnded:(id<NSDraggingInfo>)info {
  self.dropTarget = NO;
}
- (BOOL)prepareForDragOperation:(id<NSDraggingInfo>)info {
  return [self canCopyFrom:info];
}
- (BOOL)performDragOperation:(id<NSDraggingInfo>)info {
  self.dropTarget = NO;
  if (![self canCopyFrom:info])
    return NO;
  NXFieldEditor *source = info.draggingSource;
  NSString *text = [info.draggingPasteboard stringForType:NSPasteboardTypeString];
  if (!text.length || ![text isEqual:[source.string substringWithRange:source.selectedRange]])
    return NO;
  NSPoint drop = info.draggingLocation;
  if (![self.window makeFirstResponder:self])
    return NO;
  NXFieldEditor *editor = (id)self.currentEditor;
  if (!editor || editor.hasMarkedText)
    return NO;
  NSPoint point = [editor convertPoint:drop fromView:nil];
  NSUInteger index = [editor characterIndexForInsertionAtPoint:point];
  if (index > editor.string.length)
    return NO;
  [editor breakUndoCoalescing];
  [editor insertText:text replacementRange:NSMakeRange(index, 0)];
  [editor breakUndoCoalescing];
  return YES;
}
@end

@interface NXScreen : NXScope <NSWindowDelegate, NSTextFieldDelegate>
@property NXEntry entry;
@property(strong) NSWindow *window;
@property(strong) NSMutableDictionary *parts;
@property(strong) NSMutableArray<NXPart *> *draft;
@property(strong) NSMutableArray *queue;
@property(copy) NSArray *layoutKeys;
@property(copy) NSArray<NSControl *> *focusOrder;
@property BOOL closing, delivering, scheduled, failed;
@property NSUInteger ticket;
@property(copy) void (^closed)(NXScreen *);
- (void)start;
- (void)flush;
- (void)send:(int)event part:(NXPart *)part value:(id)value;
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

#import "naxus_desktop_style.h"

@implementation NXScreen
- (void)windowDidResize:(NSNotification *)note {
  (void)note;
  if (!self.layoutKeys || self.closing || self.draft)
    return;
  NSMutableArray *ordered = [NSMutableArray new];
  for (id key in self.layoutKeys)
    if (self.parts[key])
      [ordered addObject:self.parts[key]];
  layoutParts(ordered, self.window.contentView.bounds);
}
// Use template order, including buttons. AppKit chooses the next valid
// responder according to keyboard navigation settings and enabled state.
- (void)updateFocusOrder:(NSArray<NSControl *> *)controls {
  if (self.closing || [self.focusOrder isEqualToArray:controls])
    return;
  self.focusOrder = controls;
  self.window.initialFirstResponder = controls.firstObject;
  NSControl *previous = controls.lastObject;
  for (NSControl *control in controls) {
    previous.nextKeyView = control;
    previous = control;
  }
}
- (void)detach:(int)owner {
  [super detach:owner];
  for (id key in self.parts.allKeys) {
    NXPart *p = self.parts[key];
    if (p.owner == owner)
      [self remove:p];
  }
  if (!self.closing) {
    NSMutableArray *remaining = [NSMutableArray new];
    for (NSControl *control in self.focusOrder)
      if (control.window == self.window)
        [remaining addObject:control];
    [self updateFocusOrder:remaining];
  }
}
- (void)remove:(NXPart *)p {
  NSControl *control = p.control;
  control.target = nil;
  control.action = NULL;
  control.nextKeyView = nil;
  if (p.kind == 4) {
    [(id<NXEditing>)control disconnectInput];
  }
  [control removeFromSuperview];
  [p.viewport removeFromSuperview];
  [self.parts removeObjectForKey:p.key];
}
- (id)windowWillReturnFieldEditor:(NSWindow *)window toObject:(id)client {
  if (window != self.window || ![client isKindOfClass:NXInput.class] ||
      [client delegate] != self)
    return nil;
  NXInput *field = client;
  if (!field.inputEditor) {
    NXFieldEditor *editor = [[NXFieldEditor alloc] initWithFrame:NSZeroRect];
    editor.fieldEditor = YES;
    editor.richText = NO;
    editor.allowsUndo = YES;
    __weak NXScreen *weak = self;
    __weak NXInput *owner = field;
    editor.committed = ^(NXFieldEditor *sender) {
      NXScreen *screen = weak;
      NXInput *input = owner;
      if (input.currentEditor != sender)
        return;
      for (NXPart *part in screen.parts.allValues) {
        if (part.control == input && part.event) {
          [screen send:part.event part:part value:sender.string];
          return;
        }
      }
    };
    field.inputEditor = editor;
  }
  return field.inputEditor;
}
- (void)controlTextDidChange:(NSNotification *)n {
  NXFieldEditor *editor = (id)[n.object currentEditor];
  if (editor.hasMarkedText || (editor.inputDepth && editor.beforeInput))
    return;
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
#ifdef NX_UI_COMPARISON_INPUT
    NSControl<NXEditing> *input = [NX_UI_COMPARISON_INPUT new];
    input.target = self;
    input.action = @selector(changed:);
#else
    NXInput *input = [NXInput new];
    input.delegate = self;
    [input registerForDraggedTypes:@[NSPasteboardTypeString]];
#endif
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
  NSView *container = content;
  NSMutableArray *focus = [NSMutableArray new];
  BOOL styled = NO;
  for (NXPart *part in self.draft)
    if (part.style)
      styled = YES;
  for (NXPart *p in self.draft) {
    NXPart *prior = self.parts[p.key];
    if (p.kind == 7) {
      p.viewport = prior.viewport ?: makeViewport(p);
      if (!prior && p.viewport)
        [content addSubview:p.viewport];
      container = documentForPanel(p) ?: content;
      self.parts[p.key] = p;
      continue;
    }
    if (!p.style[@"flex-child"])
      container = content;
    NSControl *c = prior.control ?: [self make:p];
    p.control = c;
    if (p.kind == 4 || p.kind == 5)
      [focus addObject:c];
    self.parts[p.key] = p;
    if (p.attribute && ![prior.attribute isEqual:p.attribute])
      NX_UI_TRACE(self, "write", 3);
    if (!prior)
      [container addSubview:c];
    if (p.kind == 5) {
      NSButton *button = (NSButton *)c;
      if (![button.title isEqual:p.text])
        button.title = p.text;
    } else if (![c.stringValue isEqual:p.text]) {
      if (p.kind == 4) {
        if ([(id<NXEditing>)c applyModel:p.text])
          NX_UI_TRACE(self, "write", 0);
      } else {
        if (p.kind == 2)
          NX_UI_TRACE(self, "paragraph", [p.key integerValue]);
        c.stringValue = p.text;
      }
    }
    if (!prior)
      applyStyle(p);
    c.autoresizingMask = styled ? NSViewNotSizable : NSViewWidthSizable | NSViewMinYMargin;
  }
  self.layoutKeys = styled ? [self.draft valueForKey:@"key"] : nil;
  layoutParts(self.draft, content.bounds);
  [self updateFocusOrder:focus];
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
  self.window.initialFirstResponder = nil;
  self.focusOrder = nil;
  @try {
    self.entry(self, NXDestroy, nil);
  } @finally {
    for (NXPart *p in self.parts.allValues)
      [self remove:p];
    [self.subscriptions removeAllObjects];
    [self.outputs removeAllObjects];
    [self.owners removeAllObjects];
    [self.pending removeAllObjects];
    [self.window.undoManager removeAllActions];
    self.window.delegate = nil;
    [self.window orderOut:nil];
    [self.window close];
    self.window = nil;
    if (self.closed)
      self.closed(self);
  }
}
- (void)send:(int)event part:(NXPart *)part value:(id)value {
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
        id argument = frame[2];
        // Only internal lifecycle events take an optional numeric owner.
        if (kind == NXMount)
          argument = nil;
        if ((kind == NXAttach || kind == NXDetach) && [argument isEqual:@""])
          argument = nil;
        int answer = self.entry(self, kind, argument);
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
  self.window.autorecalculatesKeyViewLoop = NO;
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
  // Nil targets route editing to the key window's first responder.
  NSMenu *edit = [[NSMenu alloc] initWithTitle:@"編集"];
  [bar addItemWithTitle:edit.title action:NULL keyEquivalent:@""].submenu = edit;
  [edit addItemWithTitle:@"元に戻す" action:@selector(undo:) keyEquivalent:@"z"];
  NSMenuItem *redo = [edit addItemWithTitle:@"やり直す" action:@selector(redo:) keyEquivalent:@"Z"];
  redo.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagShift;
  [edit addItem:NSMenuItem.separatorItem];
  [edit addItemWithTitle:@"切り取り" action:@selector(cut:) keyEquivalent:@"x"];
  [edit addItemWithTitle:@"コピー" action:@selector(copy:) keyEquivalent:@"c"];
  [edit addItemWithTitle:@"貼り付け" action:@selector(paste:) keyEquivalent:@"v"];
  [edit addItemWithTitle:@"すべてを選択" action:@selector(selectAll:) keyEquivalent:@"a"];
  NSApp.mainMenu = bar;
  self.screens = [NSMutableArray new];
  [self open];
#ifndef NX_UI_BACKGROUND
  [NSApp activate];
#endif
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
