// Private AppKit adapter. The compiler resolves selectors and validates values.
// Frames use logical coordinates. AppKit owns backing-scale conversion.
void ui_style(NXScreen *screen, const char *key, int value) {
  NXElement *part = screen.draft.lastObject;
  if (!part.style)
    part.style = [NSMutableDictionary new];
  // Expand in cascade order so later longhands can override the shorthand.
  if (!strcmp(key, "flex")) {
    part.style[@"flex-grow"] = @1;
    part.style[@"flex-shrink"] = @1;
    part.style[@"flex-basis"] = @0;
  } else {
    part.style[@(key)] = @(value);
  }
}

static NSColor *rgbColor(NSNumber *number) {
  unsigned rgb = number.unsignedIntValue;
  return [NSColor colorWithSRGBRed:(rgb >> 16) / 255.0
                             green:((rgb >> 8) & 255) / 255.0
                              blue:(rgb & 255) / 255.0 alpha:1];
}

static void applyStyle(NXPart *part) {
  NSDictionary *style = part.style;
  NSControl *control = part.control;
  if (!style || !control)
    return;
  if (style[@"font-size"] || style[@"font-family"]) {
    CGFloat size = style[@"font-size"] ? [style[@"font-size"] doubleValue]
                                       : control.font.pointSize;
    control.font = [NSFont systemFontOfSize:size];
  }
  if (part.kind == 5) {
    NSButton *button = (id)control;
    if (style[@"background-color"]) {
      button.bordered = NO;
      button.wantsLayer = YES;
      button.layer.backgroundColor = rgbColor(style[@"background-color"]).CGColor;
    }
    if (style[@"color"])
      button.attributedTitle = [[NSAttributedString alloc]
          initWithString:part.text attributes:@{
            NSForegroundColorAttributeName: rgbColor(style[@"color"]),
            NSFontAttributeName: button.font
          }];
  } else {
    NSTextField *field = (id)control;
    if (style[@"color"])
      field.textColor = rgbColor(style[@"color"]);
    if (style[@"background-color"]) {
      field.drawsBackground = YES;
      field.backgroundColor = rgbColor(style[@"background-color"]);
    }
  }
}

static CGFloat extent(NXPart *part, NSString *key, NSString *minimum,
                      CGFloat natural) {
  NSNumber *value = part.style[key];
  return MAX([part.style[minimum] doubleValue], value ? value.doubleValue : natural);
}

static CGFloat partHeight(NXPart *part) {
  return extent(part, @"height", @"min-height", MAX(22, part.control.fittingSize.height));
}

// One line, without wrapping or maximum constraints. Resolve the main axis
// independently of AppKit and keep fractional logical coordinates.
typedef struct {
  CGFloat basis, minimum, grow, shrink, size;
  BOOL frozen;
} NXFlexItem;

static void resolveFlex(NXFlexItem *items, NSUInteger count, CGFloat available) {
  CGFloat hypothetical = 0;
  for (NSUInteger i = 0; i < count; ++i)
    hypothetical += MAX(items[i].basis, items[i].minimum);
  BOOL growing = hypothetical < available;
  for (NSUInteger i = 0; i < count; ++i) {
    NXFlexItem *item = &items[i];
    item->size = MAX(item->minimum, item->basis);
    item->frozen = growing ? !item->grow
                           : (!item->shrink || item->basis < item->minimum);
  }
  for (;;) {
    CGFloat freeSpace = available, weights = 0;
    for (NSUInteger i = 0; i < count; ++i) {
      NXFlexItem item = items[i];
      freeSpace -= item.frozen ? item.size : item.basis;
      if (!item.frozen)
        weights += growing ? item.grow : item.shrink * item.basis;
    }
    if (!weights)
      return;
    BOOL clamped = NO;
    for (NSUInteger i = 0; i < count; ++i) {
      NXFlexItem *item = &items[i];
      if (item->frozen)
        continue;
      CGFloat weight = growing ? item->grow : item->shrink * item->basis;
      item->size = item->basis + freeSpace * weight / weights;
      if (item->size < item->minimum) {
        item->size = item->minimum;
        item->frozen = YES;
        clamped = YES;
      }
    }
    if (!clamped)
      return;
  }
}

// Keep the document and every field alive across renders. A clipped
// panel has no scroll machinery, even when an editor requests scrolling.
@interface NXPanelDocument : NSView
@end
@implementation NXPanelDocument
- (BOOL)isFlipped { return YES; }
@end

static NSView *makeViewport(NXPart *panel) {
  int mode = [panel.style[@"overflow-y"] intValue];
  if (!mode)
    return nil;
  NXPanelDocument *document = [NXPanelDocument new];
  document.clipsToBounds = YES;
  if (mode == 3)
    return document;
  NSScrollView *scroll = [NSScrollView new];
  scroll.drawsBackground = NO;
  scroll.hasHorizontalScroller = NO;
  scroll.verticalScrollElasticity = NSScrollElasticityNone;
  scroll.horizontalScrollElasticity = NSScrollElasticityNone;
  scroll.documentView = document;
  return scroll;
}

static NSView *documentForPanel(NXPart *panel) {
  if ([panel.viewport isKindOfClass:NSScrollView.class])
    return ((NSScrollView *)panel.viewport).documentView;
  return panel.viewport;
}

static CGFloat layoutFlex(NXPart *panel, NSArray<NXPart *> *parts,
                          NSRange range, CGFloat width, CGFloat top) {
  BOOL column = [panel.style[@"flex-direction"] intValue] == 2;
  CGFloat pad = [panel.style[@"padding"] doubleValue];
  CGFloat gap = [panel.style[@"gap"] doubleValue];
  CGFloat gaps = range.length ? gap * (range.length - 1) : 0;
  CGFloat innerWidth = MAX(0, width - 2 * pad);
  CGFloat naturalHeight = column ? gaps : 0;
  NSMutableData *storage = [NSMutableData dataWithLength:range.length * sizeof(NXFlexItem)];
  NXFlexItem *items = storage.mutableBytes;
  for (NSUInteger j = 0; j < range.length; ++j) {
    NXPart *child = parts[range.location + j];
    NSDictionary *style = child.style;
    NSNumber *basis = style[@"flex-basis"] ?: style[column ? @"height" : @"width"];
    CGFloat natural = column ? MAX(22, child.control.fittingSize.height)
                             : child.control.fittingSize.width;
    NXFlexItem *item = &items[j];
    item->basis = basis ? basis.doubleValue : natural;
    item->minimum = [style[column ? @"min-height" : @"min-width"] doubleValue];
    item->grow = [style[@"flex-grow"] doubleValue];
    item->shrink = style[@"flex-shrink"] ? [style[@"flex-shrink"] doubleValue] : 1;
    if (column)
      naturalHeight += MAX(item->basis, item->minimum);
    else
      naturalHeight = MAX(naturalHeight, partHeight(child));
  }
  CGFloat height = extent(panel, @"height", @"min-height", naturalHeight);
  resolveFlex(items, range.length, (column ? height : innerWidth) - gaps);
  CGFloat x = pad, y = top - pad;
  if (panel.viewport) {
    panel.viewport.frame = NSMakeRect(pad, y - height, innerWidth, height);
    if ([panel.viewport isKindOfClass:NSScrollView.class]) {
      NSScrollView *scroll = (NSScrollView *)panel.viewport;
      CGFloat total = gaps;
      for (NSUInteger j = 0; j < range.length; ++j)
        total += items[j].size;
      BOOL needsBar = total > height || [panel.style[@"overflow-y"] intValue] == 2;
      if (scroll.hasVerticalScroller != needsBar)
        scroll.hasVerticalScroller = needsBar;
      innerWidth = scroll.contentSize.width;
      documentForPanel(panel).frame = NSMakeRect(0, 0, innerWidth, MAX(total, height));
    }
    x = 0;
    y = 0;
  }
  for (NSUInteger j = 0; j < range.length; ++j) {
    NXPart *child = parts[range.location + j];
    CGFloat w = column ? extent(child, @"width", @"min-width", innerWidth) : items[j].size;
    CGFloat h = column ? items[j].size : extent(child, @"height", @"min-height", height);
    if (panel.viewport) {
      child.control.frame = NSMakeRect(x, y, w, h);
      y += h + gap;
      continue;
    }
    child.control.frame = NSMakeRect(x, y - h, w, h);
    if (column)
      y -= h + gap;
    else
      x += w + gap;
  }
  return height + 2 * pad;
}

static void layoutParts(NSArray<NXPart *> *parts, NSRect bounds) {
  CGFloat y = NSHeight(bounds) - 18;
  CGFloat width = NSWidth(bounds);
  for (NSUInteger i = 0; i < parts.count; ) {
    NXPart *part = parts[i++];
    if (part.kind != 7) {
      CGFloat indent = part.kind == 6 ? 42 : 22;
      CGFloat height = partHeight(part);
      CGFloat w = extent(part, @"width", @"min-width", MAX(1, width - indent - 22));
      y -= height;
      part.control.frame = NSMakeRect(indent, y, w, height);
      y -= 9;
      continue;
    }
    NSUInteger start = i;
    while (i < parts.count && parts[i].style[@"flex-child"])
      ++i;
    y -= layoutFlex(part, parts, NSMakeRange(start, i - start), width, y) + 9;
  }
}
