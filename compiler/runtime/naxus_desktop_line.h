// macOS font and coordinate adapter. Shared surface for single and wrapped text.
#import "naxus_ui_edit.h"
#import "naxus_graphics_macos.h"
@import CoreText;

enum { NXLinePad = 6 };
@interface NXTextLine : NSObject
@property(strong) NXEditBuffer *buffer;
@property(strong) CALayer *image, *caret;
@property(strong) NSColor *ink, *paper;
@property(strong) NSFont *font;
@property(strong) NXMacGraphics *graphics;
@property uint64_t revision;
@property BOOL fallback;
- (BOOL)raster:(void *)pixels bytes:(size_t)bytes;
@end

static uint64_t lineKey(void *context, int index) {
  (void)index;
  return ((__bridge NXTextLine *)context).revision;
}
static bool paintLine(void *context, int index, void *pixels, size_t bytes) {
  (void)index;
  return [(__bridge NXTextLine *)context raster:pixels bytes:bytes];
}

@implementation NXTextLine {
  CTLineRef line;
  NSArray *shape, *paint;
@protected
  int width;
  CGFloat height, scale, lineHeight;
}
- (instancetype)init {
  if ((self = [super init])) {
    _buffer = [NXEditBuffer new];
    _graphics = [NXMacGraphics new];
    if (!_graphics)
      return nil;
    _image = _graphics.layer;
    _caret = [CALayer layer];
    _caret.backgroundColor = NSColor.systemBlueColor.CGColor;
  }
  return self;
}
- (void)dealloc {
  if (line)
    CFRelease(line);
}
- (CGFloat)x:(NSUInteger)i {
  return line ? CTLineGetOffsetForStringIndex(line, i, NULL) : 0;
}
- (NSRect)rect:(NSRange)range {
  CGFloat start = [self x:range.location];
  CGFloat end = [self x:NSMaxRange(range)];
  return NSMakeRect(NXLinePad + start - _buffer.scroll, (height - lineHeight) / 2,
                    MAX(1, end - start), lineHeight);
}
- (NSUInteger)indexAt:(CGFloat)x {
  if (!line)
    return 0;
  CGFloat local = x - NXLinePad + _buffer.scroll;
  if (local <= 0)
    return 0;
  CFIndex i = CTLineGetStringIndexForPosition(line, CGPointMake(local, 0));
  return i == kCFNotFound ? _buffer.displayLength : (NSUInteger)i;
}
- (BOOL)raster:(void *)pixels bytes:(size_t)bytes {
  size_t w = width * scale, h = height * scale;
  if (bytes != w * h * 4)
    return NO;
  CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
  CGContextRef c = CGBitmapContextCreate(
      pixels, w, h, 8, w * 4, space,
      kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little);
  CGColorSpaceRelease(space);
  if (!c)
    return NO;
  CGContextScaleCTM(c, scale, scale);
  [self drawInContext:c];
  CGContextRelease(c);
  return YES;
}
// Use the same glyphs and geometry if the input surface cannot be submitted.
- (void)drawInContext:(CGContextRef)c {
  CGRect bounds = CGRectMake(0, 0, width, height);
  CGContextClipToRect(c, bounds);
  CGContextSetFillColorWithColor(c, _paper.CGColor);
  CGContextFillRect(c, bounds);
  CGContextTranslateCTM(c, -_buffer.scroll, 0);
  CGContextSetTextMatrix(c, CGAffineTransformIdentity);
  NSRange selected = _buffer.selection;
  if (selected.length) {
    CGContextSetRGBFillColor(c, 0.68, 0.83, 1, 1);
    CGContextFillRect(
        c, CGRectMake(
               [self x:selected.location], (height - lineHeight) / 2,
               [self x:NSMaxRange(selected)] - [self x:selected.location], lineHeight));
  }
  CGContextSetTextPosition(
      c, 0,
      round((height - _font.ascender - _font.descender) / 2 * scale) / scale);
  CTLineDraw(line, c);
  if (_buffer.marked.length) {
    NSRange r = _buffer.marked;
    CGContextSetFillColorWithColor(c, _ink.CGColor);
    CGContextFillRect(
        c, CGRectMake([self x:r.location], (height - lineHeight) / 2,
                      [self x:NSMaxRange(r)] - [self x:r.location], 1));
  }
}
- (NSRange)firstFragment:(NSRange)range { return range; }
- (NSUInteger)indexAtPoint:(NSPoint)p { return [self indexAt:p.x]; }
- (void)typeset:(NSAttributedString *)str {
  if (line)
    CFRelease(line);
  line = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)str);
}
- (NSNumber *)wrapWidth { return @0; }
- (void)constrainScroll:(CGFloat)s {
  CGFloat visible = width - 1;
  CGFloat cursor = [self x:_buffer.cursor];
  CGFloat right = [self x:_buffer.displayLength];
  _buffer.scroll =
      round(s *
            MAX(0, MIN(right - visible,
                       MAX(cursor - visible, MIN(cursor, _buffer.scroll))))) /
      s;
}
- (void)show:(NSSize)size scale:(CGFloat)s focus:(BOOL)focus {
  width = floor(size.width - 2 * NXLinePad);
  height = floor(size.height);
  scale = s;
  _fallback = NO;
  if (width < 2 || height < 1 || !_font || !_ink || !_paper) {
    _image.hidden = _caret.hidden = YES;
    return;
  }
  lineHeight = MIN(height, ceil(_font.ascender - _font.descender + _font.leading));
  NSArray *key = @[ _buffer.text, _font, _ink, self.wrapWidth ];
  if (![shape isEqual:key]) {
    shape = key;
    NSAttributedString *str =
        [[NSAttributedString alloc] initWithString:_buffer.text
                                        attributes:@{
                                          NSFontAttributeName : _font,
                                          NSForegroundColorAttributeName : _ink
                                        }];
    [self typeset:str];
  }
  NSRange selection = _buffer.selection;
  [self constrainScroll:s];
  // Keep only the visible slice. Caret movement alone needs
  // no new surface, even when the caret is blinking.
  NSArray *style = @[
    shape, _paper, @(s), @(height), @(width), @(_buffer.scroll),
    [NSValue valueWithRange:selection.length ? selection : NSMakeRange(0, 0)],
    [NSValue valueWithRange:_buffer.marked]
  ];
  if (![paint isEqual:style]) {
    ++_revision;
    NXGraphicsFrame frame = {width, (int)height, (int)s, 0, (int)height, 1,
                             (__bridge void *)self, lineKey, paintLine};
    _fallback = ![_graphics draw:frame];
    paint = _fallback ? nil : style;
  }
  [CATransaction begin];
  [CATransaction setDisableActions:YES];
  _image.position = CGPointMake(NXLinePad, 0);
  _image.hidden = _fallback;
  _caret.hidden = !focus || selection.length;
  _caret.frame = [self rect:NSMakeRange(_buffer.cursor, 0)];
  [CATransaction commit];
}
@end
