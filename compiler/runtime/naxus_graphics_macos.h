#pragma once
#import "naxus_graphics.h"
@import QuartzCore;

// Main thread only. A renderer owns one layer. Stop before detaching it.
@interface NXMacGraphics : NSObject
@property(readonly) CALayer *layer;
// Non-owning view for checking cache identity and lifetime.
@property(readonly, weak) id retainedBands;
@property(readonly) int updated, reused;
@property(readonly) NSUInteger submitted, completed;
- (BOOL)draw:(NXGraphicsFrame)frame;
- (void)stop;
@end
