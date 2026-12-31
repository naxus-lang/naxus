// Private macOS adapter for the SDK's desktop code generator.
#import "naxus_macos_loop.h"
#import "naxus_ui_renderer.h"

@class NXCanvas;
@interface NXPart : NXElement
@property(strong) NSControl *control;
@property(strong) NSWindow *auxiliary;
@property(weak) NSView *container;
@property NSUInteger connection;
@property(strong) NSView *viewport;
@property(copy) void (^invalidatePaint)(void);
@property BOOL customPaint;
@property(strong) NXButtonState *buttonState;
@end
@implementation NXPart
@end

static NSRect contentRect(NXBox box, NSView *content) {
  return NSMakeRect(box.x, NSHeight(content.bounds) - box.y - box.height,
                    box.width, box.height);
}

// AppKit may expand a control's default accessibility frame beyond its
// bounds. Project the visible area on demand so moving the window is safe.
static NSRect accessibleRect(NSView *view, NXPart *part) {
  NXBox box = part.layout.visible;
  NSWindow *window = view.window;
  if (!part || !window || !box.width || !box.height)
    return NSZeroRect;
  NSView *root = window.contentView;
  return [window convertRectToScreen:[root convertRect:contentRect(box, root) toView:nil]];
}

@interface NXLabel : NSTextField
@property(weak) NXPart *part;
@end
@implementation NXLabel
- (BOOL)wantsUpdateLayer { return self.part.customPaint ? NO : super.wantsUpdateLayer; }
- (BOOL)isOpaque { return self.part.customPaint ? NO : super.isOpaque; }
- (void)drawRect:(NSRect)rect {
  if (!self.part.customPaint)
    [super drawRect:rect];
}
- (NSRect)accessibilityFrame { return accessibleRect(self, self.part); }
@end

@interface NXButton : NSButton
@property(weak) NXPart *part;
@end
@implementation NXButton
- (NSRect)accessibilityFrame { return accessibleRect(self, self.part); }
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

#import "naxus_desktop_input.h"
#import "naxus_desktop_multiline.h"

@interface NXInput : NSTextField <NSDraggingDestination, NXEditing>
@property(weak) NXPart *part;
@property(strong) NXFieldEditor *inputEditor;
@property(nonatomic) BOOL dropTarget;
@end

@implementation NXInput
- (NSRect)accessibilityFrame { return accessibleRect(self, self.part); }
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

// The host validates each axis before crossing this boundary. Borrow the
// title only until ui_run has copied it, before entering the application loop.
typedef struct {
  int32_t width, height, minWidth, minHeight, maxWidth, maxHeight;
  _Bool resizable, fullscreen;
} NXWindowSize;

static _Thread_local NXWindowSize nextSize;
static _Thread_local NaxusString nextTitle;

void ui_window(const char *packageName, const NaxusString *title, _Bool named,
               int32_t width, int32_t height, int32_t minWidth, int32_t minHeight,
               int32_t maxWidth, int32_t maxHeight, _Bool resizable, _Bool fullscreen) {
  nextSize = (NXWindowSize){width, height, minWidth, minHeight, maxWidth,
                            maxHeight, resizable, fullscreen};
  nextTitle = named ? *title : (NaxusString){packageName, strlen(packageName)};
}

@interface NXScreen : NXTree <NSWindowDelegate, NSTextFieldDelegate>
@property NXWindowSize size;
@property(copy) NSString *title;
@property NSRect normalFrame;
@property(strong) NXCanvas *canvas;
- (void)repaint;
@property NXEntry entry;
@property(strong) NSWindow *window;
@property(strong) NSMutableDictionary *parts;
@property(strong) NSMutableDictionary<NSNumber *, NXEditJournal *> *journals;
@property(strong) NSMutableArray *queue;
@property(copy) NSArray *layoutKeys;
@property(copy) NSArray<NSControl *> *focusOrder;
@property BOOL closing, delivering, scheduled, failed, placing;
@property NSUInteger ticket;
@property(copy) void (^closed)(NXScreen *);
- (void)start;
- (void)flush;
- (void)send:(int)event part:(NXPart *)part value:(id)value;
- (void)movePane:(NXPart *)part;
@end

@interface NXTextArea : NXMultilineInput
- (void)refreshViewport;
@property(weak) NXPart *part;
@end
@implementation NXTextArea
- (void)togglePane:(id)sender {
  (void)sender;
  [(NXScreen *)self.target movePane:self.part];
}
// Replacing a model starts a fresh journal. An echo of an input event,
// a style change or a window move must leave the journal intact.
- (void)bindModel:(NXPart *)part {
  NXScreen *screen = (id)self.target;
  NSNumber *slot = part.editorSlot;
  if (slot.intValue < 0)
    return;
  if (!screen.journals)
    screen.journals = [NSMutableDictionary new];
  NSNumber *key = nxSlot(part.owner, slot.intValue);
  NXEditJournal *document = screen.journals[key];
  NSString *identity = part.attribute ?: @"";
  if (!document || ![identity isEqual:document.identity] ||
      ![document.committed isEqual:part.text]) {
    if (document.composition)
      return;
    document = [NXEditJournal new];
    document.identity = identity;
    document.committed = part.text;
    NaxusString text = nxUTF8(part.text);
    document.changes = NX_UI_CALL(open, &text);
    screen.journals[key] = document;
  } else if (self.row.buffer.document != document) {
    document.shared = YES;
  }
  if (self.row.buffer.document != document) {
    [self.row.buffer connect:document];
    [self refresh];
  }
}

- (void)publish:(BOOL)changed {
  NXEditBuffer *buffer = self.row.buffer;
  NXEditJournal *document = buffer.document;
  if (document) {
    if (document.composition && document.composition != buffer)
      return;
    if (self.hasMarkedText)
      document.composition = buffer;
    else if (document.composition == buffer)
      document.composition = nil;
    if (changed) {
      document.past = buffer.state.past;
      document.committed = buffer.text;
      NXScreen *screen = (id)self.target;
      for (NXPart *peer in screen.parts.allValues) {
        if (!peer.editorSlot || peer.control == self)
          continue;
        NXTextArea *other = (id)peer.control;
        if (other.row.buffer.document != document)
          continue;
        [other.row.buffer followCommit];
        [other refreshViewport];
      }
    }
  }
  [super publish:changed];
}
- (void)cancelComposition {
  NXEditJournal *document = self.row.buffer.document;
  if (document.composition == self.row.buffer)
    document.composition = nil;
  [super cancelComposition];
}
- (void)refreshViewport {
  BOOL browsing = self.layoutText.browsing;
  self.layoutText.browsing = YES;
  [self refresh];
  self.layoutText.browsing = browsing;
}
- (void)setFrameSize:(NSSize)size {
  BOOL browsing = self.layoutText.browsing;
  self.layoutText.browsing = YES;
  [super setFrameSize:size];
  self.layoutText.browsing = browsing;
}
- (void)viewDidChangeBackingProperties {
  BOOL browsing = self.layoutText.browsing;
  self.layoutText.browsing = YES;
  [super viewDidChangeBackingProperties];
  self.layoutText.browsing = browsing;
}
- (NSRect)accessibilityFrame {
  if (self.part.auxiliary)
    return [self.window convertRectToScreen:[self convertRect:self.bounds toView:nil]];
  return accessibleRect(self, self.part);
}
- (NSSize)fittingSize {
  NSSize size = super.fittingSize;
  return NSMakeSize(size.width, size.height * 4);
}
- (void)disconnectInput {
  if (self.hasMarkedText)
    [self cancelComposition];
  self.part = nil;
  [super disconnectInput];
}
@end

@interface NXLineInput : NXEditorControl
@property(weak) NXPart *part;
@end
@implementation NXLineInput
- (NSRect)accessibilityFrame { return accessibleRect(self, self.part); }
- (void)disconnectInput {
  [super disconnectInput];
  self.part = nil;
}
@end
#import "naxus_desktop_button.h"
#import "naxus_desktop_style.h"

#import "naxus_desktop_paint.h"

@implementation NXScreen
- (void)repaint {
  if (!self.canvas || self.closing || self.placing || !self.layoutKeys || !self.root)
    return;
  NSView *content = self.window.contentView;
  // A scroll or resize can move the clip under a stationary pointer.
  if (self.canvas.stage >= 3) {
    for (NSControl *control in self.focusOrder) {
      if (![control isKindOfClass:NXActionView.class])
        continue;
      NXActionView *view = (id)control;
      NXButtonState *state = view.part.buttonState;
      if (state.hovered || state.captured)
        state.hovered = [view containsWindowPoint:view.pointerLocation];
    }
  }
  NSArray *list = displayList(self.root, self.canvas.stage, ^NXButtonState *(NXElement *node) {
    return ((NXPart *)node).buttonState;
  });
  if (NSIsEmptyRect(content.bounds)) {
    self.canvas.graphics.layer.hidden = YES;
    return;
  }
  self.canvas.graphics.layer.hidden = NO;
  if (![self.canvas present:list size:content.bounds.size scale:self.window.backingScaleFactor]) {
    // Never leave an old surface over live controls on a device failure.
    [self.canvas.graphics stop];
    self.canvas = nil;
    NSMutableArray *order = self.focusOrder.mutableCopy;
    for (NXPart *p in self.parts.allValues) {
      if (!p.customPaint)
        continue;
      p.customPaint = NO;
      if (p.buttonState) {
        NXActionView *old = (id)p.control;
        NXButton *button = old.sizing;
        BOOL focused = old == self.window.firstResponder;
        NSUInteger index = [order indexOfObjectIdenticalTo:old];
        if (index != NSNotFound)
          order[index] = button;
        p.buttonState = nil;
        old.screen = nil;
        old.part = nil;
        old.nextKeyView = nil;
        button.frame = old.frame;
        button.target = self;
        button.action = @selector(changed:);
        p.control = button;
        [old.superview replaceSubview:old with:button];
        if (focused)
          [self.window makeFirstResponder:button];
      }
      p.control.layer.mask = nil;
      p.control.needsDisplay = YES;
    }
    [self updateFocusOrder:order];
  }
}
- (void)place {
  if (self.closing || self.placing || !self.layoutKeys)
    return;
  self.placing = YES;
  @try {
    NSView *content = self.window.contentView;
    NSSize size = content.bounds.size;
    layoutTree(self, (NXLayoutSize){size.width, size.height}, ^NXLayoutSize(NXElement *node, double width) {
      return measurePart((NXPart *)node, width);
    });
    applyLayout(self.root, content);
  } @finally {
    self.placing = NO;
  }
  [self repaint];
}
- (void)windowDidResignKey:(NSNotification *)note {
  (void)note;
  if (self.canvas.stage < 3)
    return;
  for (NXPart *p in self.parts.allValues)
    [p.buttonState pointer:NXCancel inside:NO];
  [self repaint];
}
- (void)windowDidResize:(NSNotification *)note {
  (void)note;
  if (!self.draft)
    [self place];
}
- (void)windowDidChangeBackingProperties:(NSNotification *)note {
  [self windowDidResize:note];
}
// Use template order, including buttons. AppKit chooses the next valid
// responder according to keyboard navigation settings and enabled state.
- (void)updateFocusOrder:(NSArray<NSControl *> *)controls {
  if (self.closing || [self.focusOrder isEqualToArray:controls])
    return;
  self.focusOrder = controls;
  NSInteger count = controls.count;
  NSInteger first = NX_UI_CALL(tab, -1, count, false);
  self.window.initialFirstResponder = first < 0 ? nil : controls[first];
  for (NSInteger i = 0; i < count; ++i) {
    NSInteger next = NX_UI_CALL(tab, i, count, false);
    controls[i].nextKeyView = controls[next];
  }
}
- (void)detach:(int)owner {
  [super detach:owner];
  for (NSNumber *key in self.journals.allKeys)
    if ((key.longLongValue >> 32) == owner)
      [self.journals removeObjectForKey:key];
  if (!self.closing) {
    NSMutableArray *remaining = [NSMutableArray new];
    for (NSControl *control in self.focusOrder)
      if (control.window == self.window)
        [remaining addObject:control];
    [self updateFocusOrder:remaining];
  }
}
- (NXElement *)createElement {
  return [NXPart new];
}
- (void)retire:(NXElement *)element {
  NXPart *p = self.parts[element.key];
  if (!p)
    return;
  NSControl *control = p.control;
  p.invalidatePaint = nil;
  if (p.buttonState) {
    NXActionView *view = (id)control;
    view.screen = nil;
    view.part = nil;
    p.buttonState = nil;
  }
  control.target = nil;
  control.action = NULL;
  control.nextKeyView = nil;
  if (p.kind == 4) {
    [(id<NXEditing>)control disconnectInput];
  }
  [control removeFromSuperview];
  if (p.auxiliary) {
    p.auxiliary.delegate = nil;
    p.auxiliary.initialFirstResponder = nil;
    [p.auxiliary close];
    p.auxiliary = nil;
  }
  if ([p.viewport isKindOfClass:NSScrollView.class]) {
    NSScrollView *scroll = (id)p.viewport;
    [NSNotificationCenter.defaultCenter removeObserver:scroll.documentView
        name:NSViewBoundsDidChangeNotification object:scroll.contentView];
  }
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
    if (p.editorSlot) {
      NXTextArea *area = [NXTextArea new];
      if (!area)
        [NSException raise:NSInternalInconsistencyException format:@"Cannot create text area"];
      area.part = p;
      area.target = self;
      area.action = @selector(changed:);
      return area;
    }
    if (self.canvas.stage == 4) {
      NXLineInput *field = [NXLineInput new];
      if (field) {
        field.part = p;
        field.target = self;
        field.action = @selector(changed:);
        return field;
      }
    }
    NXInput *input = [NXInput new];
    input.part = p;
    input.delegate = self;
    [input registerForDraggedTypes:@[NSPasteboardTypeString]];
    return input;
  }
  if (p.kind == 5) {
    NXButton *button = [NXButton buttonWithTitle:@"" target:nil action:NULL];
    button.part = p;
    if (self.canvas && paintsElement(p, self.canvas.stage)) {
      NXActionView *view = [NXActionView new];
      view.part = p;
      view.screen = self;
      view.sizing = button;
      view.focusRingType = NSFocusRingTypeNone;
      p.buttonState = [NXButtonState new];
      return view;
    }
    button.target = self;
    button.action = @selector(changed:);
    return button;
  }
  NXLabel *label = [NXLabel wrappingLabelWithString:@""];
  label.part = p;
  label.font = p.kind == 1 ? [NSFont boldSystemFontOfSize:22]
                           : [NSFont systemFontOfSize:15];
  return label;
}
- (void)render {
  self.draft = [NSMutableArray new];
  @try {
    if (self.entry(self, NXRender, nil))
      [NSException raise:NSInternalInconsistencyException format:@"render"];
    NSString *error = [self commitTree];
    if (error)
      [NSException raise:NSInvalidArgumentException format:@"%@", error];
    NSMutableArray *keys = [NSMutableArray new], *focus = [NSMutableArray new];
    [self presentChildren:self.root keys:keys focus:focus];
    self.layoutKeys = keys;
    [self updateFocusOrder:focus];
    [self place];
  } @finally {
    self.draft = nil;
  }
}
- (void)presentChildren:(NXElement *)parent keys:(NSMutableArray *)keys
                  focus:(NSMutableArray *)focus {
  NSView *content = self.window.contentView;
  NSView *container = parent.kind == 7 ? documentForPanel((NXPart *)parent) : nil;
  for (NXPart *p in parent.children) {
    if (p.kind > 7) {
      [self presentChildren:p keys:keys focus:focus];
      continue;
    }
    [keys addObject:p.key];
    BOOL created = !self.parts[p.key];
    self.parts[p.key] = p;
    if (created && self.canvas && p.kind == 7) {
      __weak NXScreen *weak = self;
      p.invalidatePaint = ^{ [weak repaint]; };
    }
    if (p.kind == 7) {
      if (created) {
        p.viewport = makeViewport(p);
        if (p.viewport)
          [content addSubview:p.viewport];
      }
      [self presentChildren:p keys:keys focus:focus];
      continue;
    }
    if (created) {
      p.control = [self make:p];
      if (self.canvas && paintsElement(p, self.canvas.stage)) {
        p.customPaint = YES;
        p.control.wantsLayer = YES;
        // Suppress native bezel/background sublayers as well as drawRect.
        // The view remains a hit target and accessibility element.
        p.control.layer.mask = [CALayer layer];
      }
      p.control.autoresizingMask = NSViewNotSizable;
      [(container ?: content) addSubview:p.control];
    }
    NSControl *c = p.control;
    if (!p.auxiliary && NX_UI_CALL(focusable, p.kind))
      [focus addObject:c];
    BOOL styleChanged = created;
    if (p.kind == 5) {
      NSButton *button = buttonMetrics(p);
      if (![button.title isEqual:p.text]) {
        button.title = p.text;
        styleChanged = YES;
      }
    } else if (p.editorSlot && p.editorSlot.intValue >= 0) {
      [(NXTextArea *)c bindModel:p];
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
    if (styleChanged)
      applyStyle(p);
    if (p.children.count)
      [self presentChildren:p keys:keys focus:focus];
  }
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
    [self.canvas.graphics stop];
    self.canvas = nil;
    [self clearTree];
    self.journals = nil;
    [self clearBindings];
    [self.outputs removeAllObjects];
    self.current = 0;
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
      addObject:@[ @(event), part ?: NSNull.null, [value copy] ?: @"", @(part.connection) ]];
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
        if (p.connection != [frame[3] unsignedIntegerValue])
          continue;
        if (!NX_UI_CALL(live, [self.owners[@(p.owner)] longLongValue],
                        p.generation.longLongValue, self.parts[p.key] == p))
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
        self.current = frame[1] == NSNull.null ? 0 : [(NXPart *)frame[1] owner];
        int answer = self.entry(self, kind, argument);
        self.current = 0;
        self.initializing = NO;
        if (kind == NXClose || kind == NXQuit) {
          if (answer == 12)
            [self finish];
        } else if (answer) {
          [NSException raise:NSInternalInconsistencyException
                      format:@"%@ %d", self.cancelled ? @"native callback failed for event" : @"invalid event", kind];
        }
      } @catch (NSException *error) {
        fprintf(stderr, "desktop: %s\n", error.reason.UTF8String);
        self.current = 0;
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
// Rebinding a pane preserves its native selection and journal. AppKit
// clients, focus chains and pending input belong to one connection only.
- (void)movePane:(NXPart *)part {
  if (self.closing || !part || !part.editorSlot || self.parts[part.key] != part)
    return;
  NXTextArea *old = (id)part.control;
  if (old.hasMarkedText || !old.row)
    return;
  NXEditBuffer *buffer = old.row.buffer;
  double scroll = buffer.scroll;
  NSWindow *from = part.auxiliary;
  NSWindow *to = self.window;
  if (!from) {
    part.container = old.superview;
    to = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, MAX(320, NSWidth(old.bounds)),
                                                         MAX(160, NSHeight(old.bounds)))
                                     styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                               NSWindowStyleMaskResizable
                                       backing:NSBackingStoreBuffered defer:NO];
    to.releasedWhenClosed = NO;
    to.title = self.window.title;
    [to center];
  }
  NXTextArea *next = (id)[self make:part];
  [next useBuffer:buffer];
  ++part.connection;
  old.target = nil;
  old.action = NULL;
  old.nextKeyView = nil;
  // Only a move transfers the live buffer. Ordinary retirement must
  // detach its journal even if AppKit still retains the old view.
  [old useBuffer:nil];
  [old disconnectInput];
  [old removeFromSuperview];
  part.control = next;
  if (from) {
    from.delegate = nil;
    from.initialFirstResponder = nil;
    [from close];
    part.auxiliary = nil;
    [(part.container ?: self.window.contentView) addSubview:next];
    part.container = nil;
  } else {
    part.auxiliary = to;
    to.delegate = self;
    next.frame = to.contentView.bounds;
    next.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    [to.contentView addSubview:next];
    to.initialFirstResponder = next;
  }
  applyStyle(part);
  NSMutableArray *focus = [NSMutableArray new];
  for (id key in self.layoutKeys) {
    NXPart *p = self.parts[key];
    if (!p.auxiliary && NX_UI_CALL(focusable, p.kind))
      [focus addObject:p.control];
  }
  [self updateFocusOrder:focus];
  [self place];
#ifndef NX_UI_OFFSCREEN
  [to makeKeyAndOrderFront:nil];
#endif
  [to makeFirstResponder:next];
  buffer.scroll = scroll;
  [next refreshViewport];
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
  if (sender != self.window) {
    for (NXPart *part in self.parts.allValues)
      if (part.auxiliary == sender) {
        [self movePane:part];
        break;
      }
    return NO;
  }
  [self send:NXClose part:nil value:nil];
  return NO;
}
- (void)normalLimits {
  NXWindowSize s = self.size;
  self.window.contentMinSize = NSMakeSize(s.minWidth, s.minHeight);
  self.window.contentMaxSize = NSMakeSize(s.maxWidth ? s.maxWidth : CGFLOAT_MAX,
                                          s.maxHeight ? s.maxHeight : CGFLOAT_MAX);
  if (!s.resizable)
    self.window.styleMask &= ~NSWindowStyleMaskResizable;
}
- (void)windowWillEnterFullScreen:(NSNotification *)notification {
  self.normalFrame = self.window.frame;
  self.window.contentMinSize = NSZeroSize;
  self.window.contentMaxSize = NSMakeSize(CGFLOAT_MAX, CGFLOAT_MAX);
}
- (void)restoreNormalWindow {
  [self normalLimits];
  [self.window setFrame:self.normalFrame display:YES];
}
- (void)windowDidExitFullScreen:(NSNotification *)notification {
  [self restoreNormalWindow];
}
- (void)windowDidFailToEnterFullScreen:(NSWindow *)window {
  [self restoreNormalWindow];
}
- (void)start {
  self.parts = [NSMutableDictionary new];
  self.queue = [NSMutableArray new];
  self.window = [[NSWindow alloc]
      initWithContentRect:NSMakeRect(120, 200, self.size.width, self.size.height)
                styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                          NSWindowStyleMaskResizable
                  backing:NSBackingStoreBuffered
                    defer:NO];
  self.window.releasedWhenClosed = NO;
  self.window.contentView.clipsToBounds = YES;
  // Private comparison switch. The standard controls remain the default.
  const char *stage = getenv("NX_UI_PAINT_STAGE");
  if (stage && stage[0] >= '1' && stage[0] <= '4' && !stage[1]) {
    NXMacGraphics *graphics = [NXMacGraphics new];
    if (graphics) {
      self.canvas = [NXCanvas new];
      self.canvas.stage = stage[0] - '0';
      self.canvas.graphics = graphics;
      self.window.contentView.wantsLayer = YES;
      [self.window.contentView.layer insertSublayer:graphics.layer atIndex:0];
    }
  }
  self.window.autorecalculatesKeyViewLoop = NO;
  self.window.delegate = self;
  self.window.title = self.title;
  self.window.collectionBehavior |= NSWindowCollectionBehaviorFullScreenPrimary;
  if (!self.size.fullscreen)
    [self normalLimits];
  [self send:NXMount part:nil value:nil];
  [self send:NXRender part:nil value:nil];
#ifndef NX_UI_OFFSCREEN
  [self.window makeKeyAndOrderFront:nil];
  if (self.size.fullscreen)
    [self.window toggleFullScreen:nil];
#endif
  // AppKit does not automatically enter a custom field in a background window.
  if ([self.window.initialFirstResponder isKindOfClass:NXEditorControl.class])
    [self.window makeFirstResponder:self.window.initialFirstResponder];
}
@end

@interface NXApplication : NSObject <NSApplicationDelegate>
@property NXWindowSize size;
@property(copy) NSString *title;
@property NXEntry entry;
@property(strong) NSMutableArray<NXScreen *> *screens;
@property int status;
- (NXScreen *)open;
@end
@implementation NXApplication
- (NXScreen *)open {
  NXScreen *s = [NXScreen new];
  s.entry = self.entry;
  s.size = self.size;
  s.title = self.title;
  [self.screens addObject:s];
  __weak NXApplication *weak = self;
  s.closed = ^(NXScreen *screen) {
    NXApplication *app = weak;
    if (screen.failed)
      app.status = 1;
    [app.screens removeObjectIdenticalTo:screen];
    if (!app.screens.count) {
      nx_mac_stop();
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
  [edit addItem:NSMenuItem.separatorItem];
  [edit addItemWithTitle:@"ペインを分離・再結合" action:@selector(togglePane:) keyEquivalent:@""];
  NSApp.mainMenu = bar;
  self.screens = [NSMutableArray new];
  [self open];
#if !defined(NX_UI_BACKGROUND) && !defined(NX_UI_OFFSCREEN)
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

// The application decides whether an action may interrupt composition.
// Auxiliary windows share the same screen as the event's originating view.
int nx_desktop_composing(void) {
  if (!NSThread.isMainThread || ![NSApp.delegate isKindOfClass:NXApplication.class])
    return 0;
  for (NXScreen *screen in [(NXApplication *)NSApp.delegate screens])
    if (screen.delivering)
      for (NXEditJournal *journal in screen.journals.allValues)
        if (journal.composition)
          return 1;
  return 0;
}

int ui_run(NXEntry entry) {
  @autoreleasepool {
    NXApplication *app = [NXApplication new];
    app.entry = entry;
    app.size = nextSize;
    app.title = [[NSString alloc] initWithBytes:nextTitle.data
                                       length:nextTitle.len
                                     encoding:NSUTF8StringEncoding];
    nextTitle = (NaxusString){0};
    if (!app.title)
      return 1;
    nx_mac_run(app);
    return app.status;
  }
}
