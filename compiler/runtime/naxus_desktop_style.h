// macOS measurement, controls and coordinate conversion for desktop layout.
static NSColor *rgbColor(NSNumber *number) {
  unsigned rgb = number.unsignedIntValue;
  return [NSColor colorWithSRGBRed:(rgb >> 16) / 255.0
                             green:((rgb >> 8) & 255) / 255.0
                              blue:(rgb & 255) / 255.0 alpha:1];
}

static NSButton *buttonMetrics(NXPart *part) {
  return part.buttonState ? ((NXActionView *)part.control).sizing : (NSButton *)part.control;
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
    NSButton *button = buttonMetrics(part);
    if (part.buttonState && (style[@"font-size"] || style[@"font-family"]))
      button.font = control.font;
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

// Keep the document and every field alive across renders. A clipped
// panel has no scroll machinery, even when an editor requests scrolling.
@interface NXPanelDocument : NSView
@property(weak) NXPart *panel;
@end
@implementation NXPanelDocument
- (BOOL)isFlipped { return YES; }
- (void)scrolled:(NSNotification *)note {
  NSClipView *clip = note.object;
  NXPart *panel = self.panel;
  if (panel)
    projectPanel(panel, NSMinY(clip.bounds));
  if (panel.invalidatePaint)
    panel.invalidatePaint();
}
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
  document.panel = panel;
  scroll.contentView.postsBoundsChangedNotifications = YES;
  [NSNotificationCenter.defaultCenter addObserver:document selector:@selector(scrolled:)
      name:NSViewBoundsDidChangeNotification object:scroll.contentView];
  return scroll;
}

static NSView *documentForPanel(NXPart *panel) {
  if ([panel.viewport isKindOfClass:NSScrollView.class])
    return ((NSScrollView *)panel.viewport).documentView;
  return panel.viewport;
}

static NXLayoutSize measurePart(NXPart *part, double width) {
  if (part.kind == 7) {
    NSScrollView *scroll = (id)part.viewport;
    NSSize content = [NSScrollView contentSizeForFrameSize:NSMakeSize(width, 1)
        horizontalScrollerClass:nil verticalScrollerClass:NSScroller.class
        borderType:scroll.borderType controlSize:NSControlSizeRegular
        scrollerStyle:scroll.scrollerStyle];
    return (NXLayoutSize){MAX(0, content.width), 0};
  }
  NSControl *control = part.control;
  if ([control isKindOfClass:NXLabel.class]) {
    NSSize text = width < 0 ? control.cell.cellSize :
        [control.cell cellSizeForBounds:NSMakeRect(0, 0, MAX(width, 1), CGFLOAT_MAX)];
    return (NXLayoutSize){ceil(text.width), ceil(text.height)};
  }
  NSSize size = control.fittingSize;
  return (NXLayoutSize){size.width, size.height};
}

static void applyLayout(NXElement *parent, NSView *content) {
  for (NXPart *part in parent.children) {
    NXLayout box = part.layout;
    if (part.viewport) {
      part.viewport.frame = contentRect(box.frame, content);
      if ([part.viewport isKindOfClass:NSScrollView.class]) {
        NSScrollView *scroll = (id)part.viewport;
        if (scroll.hasVerticalScroller != box.scroller)
          scroll.hasVerticalScroller = box.scroller;
        scroll.documentView.frame = NSMakeRect(0, 0, box.documentSize.width, box.documentSize.height);
        projectPanel(part, NSMinY(scroll.contentView.bounds));
      }
    } else if (part.control && !part.auxiliary) {
      if (parent.kind == 7 && ((NXPart *)parent).viewport) {
        NXBox local = box.documentFrame;
        part.control.frame = NSMakeRect(local.x, local.y, local.width, local.height);
      } else
        part.control.frame = contentRect(box.frame, content);
    }
    if (part.children.count)
      applyLayout(part, content);
  }
}
