// Private SDK editor for document hosts. No knowledge of files or ViewPlan.
#import "naxus_desktop_input.h"

@interface NXTextFragment : NSObject
@property NSRange range; // excludes hard line separators
@property(strong) id glyphs;
@end
@implementation NXTextFragment
- (CGFloat)offset:(NSUInteger)i {
  return _glyphs ? CTLineGetOffsetForStringIndex((__bridge CTLineRef)_glyphs, i,
                                                 NULL)
                 : 0;
}
- (NSUInteger)hit:(CGFloat)x {
  if (!_glyphs || x <= 0)
    return _range.location;
  CFIndex i = CTLineGetStringIndexForPosition((__bridge CTLineRef)_glyphs,
                                              CGPointMake(x, 0));
  return i == kCFNotFound ? NSMaxRange(_range)
                          : MIN((NSUInteger)i, NSMaxRange(_range));
}
@end

@interface NXWrappedText : NXTextLine
@property BOOL browsing;
@end
@implementation NXWrappedText {
  NSArray<NXTextFragment *> *rows;
}
- (NSNumber *)wrapWidth {
  return @(width);
}
- (void)typeset:(NSAttributedString *)str {
  CTTypesetterRef setter = CTTypesetterCreateWithAttributedString(
      (__bridge CFAttributedStringRef)str);
  NSMutableArray *result = [NSMutableArray array];
  NSString *text = str.string;
  NSUInteger start = 0;
  for (;;) {
    NSUInteger next, end;
    [text getLineStart:NULL
                   end:&next
           contentsEnd:&end
              forRange:NSMakeRange(start, 0)];
    do {
      NSUInteger count = end - start;
      if (count) {
        CFIndex n = CTTypesetterSuggestLineBreak(setter, start, width - 1);
        if (n <= 0)
          n = [text rangeOfComposedCharacterSequenceAtIndex:start].length;
        count = MIN(count, (NSUInteger)n);
      }
      NXTextFragment *row = [NXTextFragment new];
      row.range = NSMakeRange(start, count);
      if (count)
        row.glyphs = CFBridgingRelease(
            CTTypesetterCreateLine(setter, CFRangeMake(start, count)));
      [result addObject:row];
      start += count;
    } while (start < end);
    if (end == text.length)
      break;
    start = next;
  }
  CFRelease(setter);
  rows = result;
}
// At a soft wrap the shared insertion position belongs to the next row.
- (NSInteger)rowAt:(NSUInteger)i {
  NSInteger lo = 0, hi = rows.count;
  while (lo + 1 < hi) {
    NSInteger mid = (lo + hi) / 2;
    if (rows[mid].range.location <= i)
      lo = mid;
    else
      hi = mid;
  }
  return lo;
}
- (CGFloat)bottom:(NSInteger)n {
  return height + self.buffer.scroll - (n + 1) * lineHeight;
}
- (NSRange)firstFragment:(NSRange)r {
  NSRange row = rows[[self rowAt:r.location]].range;
  NSUInteger end = MAX(r.location, NSMaxRange(row));
  return NSMakeRange(r.location, MIN(r.length, end - r.location));
}
- (NSRect)rect:(NSRange)r {
  NSInteger n = [self rowAt:r.location];
  NXTextFragment *row = rows[n];
  CGFloat x = [row offset:r.location];
  return NSMakeRect(NXLinePad + x, [self bottom:n],
                    MAX(1, [row offset:NSMaxRange(r)] - x), lineHeight);
}
- (NSUInteger)indexAtPoint:(NSPoint)p {
  if (!lineHeight)
    return 0;
  // AppKit rectangles include the lower edge, including the IME origin.
  NSInteger n = ceil((height + self.buffer.scroll - p.y) / lineHeight) - 1;
  return [rows[MAX(0, MIN(n, (NSInteger)rows.count - 1))] hit:p.x - NXLinePad];
}
- (NSUInteger)vertical:(NSInteger)delta x:(CGFloat)x {
  NSInteger n = [self rowAt:self.buffer.cursor] + delta;
  if (n < 0)
    return 0;
  if (n >= (NSInteger)rows.count)
    return self.buffer.displayLength;
  return [rows[n] hit:x];
}
- (NSRange)currentLine {
  return rows[[self rowAt:self.buffer.cursor]].range;
}
- (void)constrainScroll:(CGFloat)s {
  CGFloat y = [self rowAt:self.buffer.cursor] * lineHeight;
  CGFloat offset = self.buffer.scroll;
  if (!_browsing)
    offset = MAX(y + lineHeight - height, MIN(y, offset));
  self.buffer.scroll =
      round(MAX(0, MIN(offset, rows.count * lineHeight - height)) * s) / s;
}
- (void)drawInContext:(CGContextRef)c {
  CGRect bounds = CGRectMake(0, 0, width, height);
  CGContextClipToRect(c, bounds);
  CGContextSetFillColorWithColor(c, self.paper.CGColor);
  CGContextFillRect(c, bounds);
  CGContextSetTextMatrix(c, CGAffineTransformIdentity);
  for (NSUInteger n = floor(self.buffer.scroll / lineHeight); n < rows.count;
       n++) {
    CGFloat y = [self bottom:n];
    if (y + lineHeight <= 0)
      break;
    NXTextFragment *row = rows[n];
    NSRange r = row.range;
    NSRange sel = self.buffer.selection;
    if (sel.length &&
        sel.location < (n + 1 < rows.count ? rows[n + 1].range.location
                                           : self.buffer.displayLength) &&
        NSMaxRange(sel) > r.location) {
      CGFloat left = [row offset:MAX(sel.location, r.location)];
      CGFloat right = NSMaxRange(sel) > NSMaxRange(r)
                          ? width
                          : [row offset:NSMaxRange(sel)];
      CGContextSetRGBFillColor(c, 0.68, 0.83, 1, 1);
      CGContextFillRect(c, CGRectMake(left, y, right - left, lineHeight));
    }
    if (!row.glyphs)
      continue;
    CGFloat baseline =
        y + (lineHeight - self.font.ascender - self.font.descender) / 2;
    CGContextSetTextPosition(c, 0, round(baseline * scale) / scale);
    CTLineDraw((__bridge CTLineRef)row.glyphs, c);
    NSRange mark = NSIntersectionRange(r, self.buffer.marked);
    if (mark.length) {
      CGFloat left = [row offset:mark.location];
      CGContextSetFillColorWithColor(c, self.ink.CGColor);
      CGContextFillRect(
          c, CGRectMake(left, y, [row offset:NSMaxRange(mark)] - left, 1));
    }
  }
}
@end

@interface NXMultilineInput : NXEditorControl
@end
@implementation NXMultilineInput {
  CGFloat preferredX;
  BOOL movingVertically, hasPreferredX;
}
- (NXTextLine *)newLayout {
  return [NXWrappedText new];
}
- (NXWrappedText *)layoutText {
  return (NXWrappedText *)self.row;
}
- (NSString *)accessibilityRole {
  return NSAccessibilityTextAreaRole;
}
- (NSString *)plainText:(id)value {
  return [value isKindOfClass:NSAttributedString.class] ? [value string]
                                                        : value;
}
- (void)refresh {
  if (!movingVertically)
    hasPreferredX = NO;
  [super refresh];
  if (self.row)
    self.row.caret.hidden |=
        !NSIntersectsRect(self.bounds, self.row.caret.frame);
}
- (void)scrollWheel:(NSEvent *)event {
  NXWrappedText *layout = self.layoutText;
  layout.browsing = YES;
  layout.buffer.scroll -=
      event.scrollingDeltaY *
      (event.hasPreciseScrollingDeltas ? 1 : self.font.pointSize);
  [self refresh];
  layout.browsing = NO;
}
- (void)insertNewline:(id)sender {
  if (!self.hasMarkedText)
    [self insertText:@"\n" replacementRange:NSMakeRange(NSNotFound, 0)];
}
- (void)insertText:(id)value replacementRange:(NSRange)r {
  if (self.hasMarkedText && ![self plainText:value].length &&
      (r.location == NSNotFound || NSEqualRanges(r, self.markedRange)))
    [self cancelComposition];
  else
    [super insertText:value replacementRange:r];
}
- (void)setMarkedText:(id)value
        selectedRange:(NSRange)s
     replacementRange:(NSRange)r {
  if (![self plainText:value].length) {
    [self cancelComposition];
    return;
  }
  [super setMarkedText:value selectedRange:s replacementRange:r];
}
- (void)moveVertical:(NSInteger)delta extend:(BOOL)extend {
  NXWrappedText *layout = self.layoutText;
  if (!hasPreferredX)
    preferredX =
        NSMinX([layout rect:NSMakeRange(layout.buffer.cursor, 0)]) - NXLinePad;
  movingVertically = hasPreferredX = YES;
  [layout.buffer move:[layout vertical:delta x:preferredX] extend:extend];
  [self refresh];
  movingVertically = NO;
}
- (void)moveUp:(id)sender {
  [self moveVertical:-1 extend:NO];
}
- (void)moveDown:(id)sender {
  [self moveVertical:1 extend:NO];
}
- (void)moveUpAndModifySelection:(id)sender {
  [self moveVertical:-1 extend:YES];
}
- (void)moveDownAndModifySelection:(id)sender {
  [self moveVertical:1 extend:YES];
}
- (void)moveToBeginningOfLine:(id)sender {
  [self.row.buffer move:self.layoutText.currentLine.location extend:NO];
  [self refresh];
}
- (void)moveToEndOfLine:(id)sender {
  [self.row.buffer move:NSMaxRange(self.layoutText.currentLine) extend:NO];
  [self refresh];
}
@end
