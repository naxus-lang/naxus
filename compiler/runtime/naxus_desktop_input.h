@import AppKit;
// Both editors own their transient state. A model write never emits input.
@protocol NXEditing
- (BOOL)applyModel:(NSString *)text;
- (void)disconnectInput;
@end

#import "naxus_desktop_line.h"
@interface NXEditorControl : NSControl <NSTextInputClient, NXEditing>
@property(strong) NXTextLine *row;
@property(strong) NSColor *textColor, *backgroundColor;
@property BOOL drawsBackground;
@property(strong) NSPasteboard *clipboard;
@end
@implementation NXEditorControl {
  NXEditBuffer *edit;
  BOOL focused;
}
@synthesize font = _font, target = _target, action = _action;
- (NXTextLine *)newLayout { return [NXTextLine new]; }
- (NSString *)plainText:(id)value { return nxSingleLine(value); }
- (instancetype)initWithFrame:(NSRect)frame {
  if ((self = [super initWithFrame:frame])) {
    _row = [self newLayout];
    if (!_row)
      return nil;
    edit = _row.buffer;
    self.font = [NSFont systemFontOfSize:16];
    _textColor = NSColor.textColor;
    _backgroundColor = NSColor.textBackgroundColor;
    self.wantsLayer = YES;
    [self.layer addSublayer:_row.image];
    [self.layer addSublayer:_row.caret];
    CABasicAnimation *blink =
        [CABasicAnimation animationWithKeyPath:@"opacity"];
    blink.fromValue = @1;
    blink.toValue = @0;
    blink.duration = 0.55;
    blink.autoreverses = YES;
    blink.repeatCount = HUGE_VALF;
    [_row.caret addAnimation:blink forKey:@"blink"];
    self.layer.cornerRadius = 5;
    self.layer.borderWidth = 1;
  }
  return self;
}
- (BOOL)isAccessibilityElement { return YES; }
- (NSString *)accessibilityRole { return NSAccessibilityTextFieldRole; }
- (id)accessibilityValue { return self.stringValue; }
- (NSRange)accessibilitySelectedTextRange { return self.selectedRange; }
- (id)accessibilityHitTest:(NSPoint)point {
  return NSPointInRect(point, self.accessibilityFrame) ? self : nil;
}
- (NSSize)fittingSize {
  return NSMakeSize(100, MAX(32, ceil(self.font.ascender - self.font.descender + self.font.leading) + 8));
}
- (BOOL)acceptsFirstResponder {
  return edit != nil && self.window != nil;
}
// Text inputs participate regardless of the button navigation preference.
- (BOOL)canBecomeKeyView {
  return self.acceptsFirstResponder && !self.hiddenOrHasHiddenAncestor;
}
- (BOOL)becomeFirstResponder {
  if (!edit)
    return NO;
  focused = YES;
  [self refresh];
  return YES;
}
- (BOOL)resignFirstResponder {
  focused = NO;
  if (self.hasMarkedText) {
    [self unmarkText];
    [self.inputContext discardMarkedText];
  }
  [self refresh];
  return YES;
}
- (void)useBuffer:(NXEditBuffer *)buffer {
  _row.buffer = buffer;
  edit = buffer;
}
- (void)disconnectInput {
  [edit reset:@""];
  edit = nil;
  [self.inputContext discardMarkedText];
  if (self.window.firstResponder == self)
    [self.window makeFirstResponder:nil];
  [_row.graphics stop];
  [_row.caret removeFromSuperlayer];
  _row = nil;
}
- (void)refresh {
  if (!edit || !self.window)
    return;
  self.layer.borderColor =
      (focused ? NSColor.systemBlueColor : NSColor.separatorColor).CGColor;
  self.layer.backgroundColor = _backgroundColor.CGColor;
  _row.font = self.font;
  _row.ink = _textColor;
  _row.paper = _backgroundColor;
  BOOL fallback = _row.fallback;
  [_row show:self.bounds.size
       scale:self.window.backingScaleFactor
       focus:focused];
  if (fallback || _row.fallback)
    self.needsDisplay = YES;
  [self.inputContext invalidateCharacterCoordinates];
}
- (void)drawRect:(NSRect)dirty {
  (void)dirty;
  if (_row.fallback) {
    CGContextRef context = NSGraphicsContext.currentContext.CGContext;
    CGContextSaveGState(context);
    CGContextTranslateCTM(context, NXLinePad, 0);
    [_row drawInContext:context];
    CGContextRestoreGState(context);
  }
}
- (void)setFrameSize:(NSSize)size {
  [super setFrameSize:size];
  [self refresh];
}
- (void)viewDidChangeBackingProperties {
  [super viewDidChangeBackingProperties];
  [self refresh];
}
- (NSString *)stringValue {
  return edit.text ?: @"";
}
- (BOOL)applyModel:(NSString *)text {
  if (!edit || self.hasMarkedText)
    return NO;
  [edit reset:[self plainText:text]];
  [self refresh];
  return YES;
}
- (void)publish:(BOOL)changed {
  [self refresh];
  if (changed && self.target)
    [self sendAction:self.action to:self.target];
}
- (BOOL)hasMarkedText {
  return edit.marked.length > 0;
}
- (NSRange)markedRange {
  return edit ? edit.marked : NSMakeRange(NSNotFound, 0);
}
- (NSRange)selectedRange {
  return edit.selection;
}
- (NSArray *)validAttributesForMarkedText {
  return @[];
}
- (void)setMarkedText:(id)value
        selectedRange:(NSRange)s
     replacementRange:(NSRange)r {
  [self publish:[edit replace:r with:[self plainText:value] mark:YES selection:s]];
}
- (void)insertText:(id)value replacementRange:(NSRange)r {
  [self publish:[edit replace:r
                         with:[self plainText:value]
                         mark:NO
                    selection:NSMakeRange(0, 0)]];
}
- (void)unmarkText {
  [self publish:[edit finish]];
}
- (NSAttributedString *)attributedSubstringForProposedRange:(NSRange)r
                                                actualRange:
                                                    (NSRangePointer)actual {
  if (!edit || r.location > edit.displayLength)
    return nil;
  r = nxEditRange(r, edit.displayLength);
  if (actual)
    *actual = r;
  return [[NSAttributedString alloc]
      initWithString:[edit substring:r]
          attributes:@{NSFontAttributeName : self.font}];
}
- (NSRect)firstRectForCharacterRange:(NSRange)r
                         actualRange:(NSRangePointer)actual {
  r = [_row firstFragment:nxEditRange(r, edit.displayLength)];
  if (actual)
    *actual = r;
  NSRect rect = [self.window convertRectToScreen:[self convertRect:[_row rect:r]
                                                            toView:nil]];
  return rect;
}
- (NSUInteger)characterIndexForPoint:(NSPoint)screen {
  NSPoint p = [self convertPoint:[self.window convertPointFromScreen:screen]
                        fromView:nil];
  return [_row indexAtPoint:p];
}
- (void)mouseDown:(NSEvent *)event {
  if (!edit || ![self.window makeFirstResponder:self])
    return;
  if (self.hasMarkedText) {
    [self unmarkText];
    [self.inputContext discardMarkedText];
  }
  if (event.clickCount >= 2) {
    [self selectAll:nil];
    return;
  }
  [edit move:[_row indexAtPoint:[self convertPoint:event.locationInWindow
                                     fromView:nil]]
      extend:(event.modifierFlags & NSEventModifierFlagShift) != 0];
  [self refresh];
}
- (void)mouseDragged:(NSEvent *)event {
  if (self.hasMarkedText)
    return;
  [edit move:[_row indexAtPoint:[self convertPoint:event.locationInWindow
                                     fromView:nil]]
      extend:YES];
  [self refresh];
}
- (void)keyDown:(NSEvent *)event {
  [self interpretKeyEvents:@[ event ]];
}
- (void)cancelComposition {
  [edit cancel];
  [self refresh];
}
- (void)doCommandBySelector:(SEL)cmd {
  if (self.hasMarkedText) {
    if (cmd == @selector(cancelOperation:)) {
      [self cancelComposition];
      [self.inputContext discardMarkedText];
    }
    return;
  }
  [super doCommandBySelector:cmd];
}
- (void)insertTab:(id)sender {
  (void)sender;
  if (edit && !self.hasMarkedText)
    [self.window selectNextKeyView:self];
}
- (void)insertBacktab:(id)sender {
  (void)sender;
  if (edit && !self.hasMarkedText)
    [self.window selectPreviousKeyView:self];
}
- (void)moveRight:(id)sender {
  (void)sender;
  [edit arrow:YES];
  [self refresh];
}
- (void)moveLeft:(id)sender {
  (void)sender;
  [edit arrow:NO];
  [self refresh];
}
- (void)moveLeftAndModifySelection:(id)sender {
  (void)sender;
  [edit move:[edit step:NO] extend:YES];
  [self refresh];
}
- (void)moveRightAndModifySelection:(id)sender {
  (void)sender;
  [edit move:[edit step:YES] extend:YES];
  [self refresh];
}
- (void)moveToBeginningOfLine:(id)sender {
  (void)sender;
  [edit move:0 extend:NO];
  [self refresh];
}
- (void)moveToEndOfLine:(id)sender {
  (void)sender;
  [edit move:edit.displayLength extend:NO];
  [self refresh];
}
- (void)erase:(BOOL)forward {
  NSRange r = [edit deletion:forward];
  if (r.length)
    [self insertText:@"" replacementRange:r];
}
- (void)deleteBackward:(id)sender {
  (void)sender;
  [self erase:NO];
}
- (void)deleteForward:(id)sender {
  (void)sender;
  [self erase:YES];
}
- (BOOL)validateMenuItem:(NSMenuItem *)item {
  if (!edit || self.hasMarkedText)
    return NO;
  if (item.action == @selector(undo:))
    return [edit canRestore:NO];
  if (item.action == @selector(redo:))
    return [edit canRestore:YES];
  if (item.action == @selector(copy:) || item.action == @selector(cut:))
    return edit.selection.length > 0;
  return YES;
}
- (void)undo:(id)sender {
  (void)sender;
  if ([edit restore:NO])
    [self publish:YES];
}
- (void)redo:(id)sender {
  (void)sender;
  if ([edit restore:YES])
    [self publish:YES];
}
- (void)selectAll:(id)sender {
  (void)sender;
  if (!edit || self.hasMarkedText)
    return;
  [edit move:0 extend:NO];
  [edit move:edit.displayLength extend:YES];
  [self refresh];
}
- (NSPasteboard *)board {
  return _clipboard ?: NSPasteboard.generalPasteboard;
}
- (void)copy:(id)sender {
  (void)sender;
  if (!edit.selection.length || self.hasMarkedText)
    return;
  [self.board clearContents];
  [self.board setString:[edit substring:edit.selection]
                forType:NSPasteboardTypeString];
}
- (void)cut:(id)sender {
  if (!edit.selection.length || self.hasMarkedText)
    return;
  [self copy:sender];
  [self erase:NO];
}
- (void)paste:(id)sender {
  (void)sender;
  if (!edit || self.hasMarkedText)
    return;
  NSString *value = [self.board stringForType:NSPasteboardTypeString];
  if (value)
    [self insertText:value replacementRange:edit.selection];
}
@end
