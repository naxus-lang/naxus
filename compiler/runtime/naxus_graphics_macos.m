#import "naxus_graphics_macos.h"
@import IOSurface;
@import Metal;

static id<MTLTexture> outputTexture(id<MTLDevice> device, int w, int h) {
  size_t stride = IOSurfaceAlignProperty(kIOSurfaceBytesPerRow, w * 4);
  NSDictionary *properties = @{
    (id)kIOSurfaceWidth : @(w),
    (id)kIOSurfaceHeight : @(h),
    (id)kIOSurfaceBytesPerElement : @4,
    (id)kIOSurfaceBytesPerRow : @(stride),
    (id)kIOSurfaceAllocSize :
        @(IOSurfaceAlignProperty(kIOSurfaceAllocSize, stride * h)),
    (id)kIOSurfacePixelFormat : @((uint32_t)'BGRA')
  };
  IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)properties);
  if (!surface)
    return nil;
  IOSurfaceSetValue(surface, kIOSurfaceColorSpace, kCGColorSpaceSRGB);
  MTLTextureDescriptor *d = [MTLTextureDescriptor
      texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                   width:w
                                  height:h
                               mipmapped:NO];
  d.storageMode = MTLStorageModeShared;
  id<MTLTexture> texture = [device newTextureWithDescriptor:d
                                                  iosurface:surface
                                                      plane:0];
  CFRelease(surface);
  return texture;
}

@implementation NXMacGraphics {
  id<MTLCommandQueue> queue;
  id<MTLTexture> store;
  NSMutableData *metadata;
  int slots, scale, bandHeight;
  BOOL drawing;
}
- (instancetype)init {
  if ((self = [super init])) {
    queue = [MTLCreateSystemDefaultDevice() newCommandQueue];
    if (!queue)
      return nil;
    _layer = [CALayer layer];
    _layer.anchorPoint = CGPointZero;
  }
  return self;
}
- (BOOL)draw:(NXGraphicsFrame)f {
  NXVisible v;
  if (!NSThread.isMainThread || !queue || drawing || !nx_visible(f, &v))
    return NO;
  // Apple Silicon 2D texture dimensions. Check before scaling or allocating.
  int limit = 16384 / f.scale;
  if (f.width > limit || f.height > limit || f.bandHeight > limit / v.slots)
    return NO;
  drawing = YES;
  BOOL ok;
  @autoreleasepool {
    ok = [self compose:f visible:v];
    // Uncommitted patches and failed submissions must never become hits.
    if (!ok) {
      store = nil;
      metadata = nil;
    }
  }
  drawing = NO;
  return ok;
}
- (BOOL)compose:(NXGraphicsFrame)f visible:(NXVisible)v {
  int w = f.width * f.scale, h = f.height * f.scale, b = f.bandHeight * f.scale;
  id<MTLDevice> device = queue.device;
  if (!store || scale != f.scale || bandHeight != f.bandHeight ||
      slots < v.slots || store.width < (NSUInteger)w) {
    slots = v.slots;
    scale = f.scale;
    bandHeight = f.bandHeight;
    MTLTextureDescriptor *d = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                     width:w
                                    height:b * slots
                                 mipmapped:NO];
    d.storageMode = MTLStorageModePrivate;
    store = [device newTextureWithDescriptor:d];
    metadata = [NSMutableData dataWithLength:slots * sizeof(NXBand)];
    if (!store || !metadata)
      return NO;
  }
  // Never overwrite a surface still owned by the compositor.
  id<MTLTexture> target = outputTexture(device, w, h);
  if (!target)
    return NO;
  id<MTLCommandBuffer> cmd = [queue commandBuffer];
  id<MTLBlitCommandEncoder> blit = [cmd blitCommandEncoder];
  if (!blit)
    return NO;
  NXBand *bands = metadata.mutableBytes;
  _updated = _reused = 0;
  for (int i = v.first; i <= v.last; ++i) {
    int slot = i % slots;
    NXBand next = {i, f.width, f.key(f.context, i)};
    if (nx_reuse(bands[slot], next)) {
      _reused++;
    } else {
      id<MTLBuffer> pixels =
          [device newBufferWithLength:(size_t)w * b * 4
                              options:MTLResourceStorageModeShared];
      if (!pixels || !f.paint(f.context, i, pixels.contents, pixels.length)) {
        [blit endEncoding];
        return NO;
      }
      [blit copyFromBuffer:pixels
                 sourceOffset:0
            sourceBytesPerRow:w * 4
          sourceBytesPerImage:(size_t)w * b * 4
                   sourceSize:MTLSizeMake(w, b, 1)
                    toTexture:store
             destinationSlice:0
             destinationLevel:0
            destinationOrigin:MTLOriginMake(0, slot * b, 0)];
      bands[slot] = next;
      _updated++;
    }
  }
  // A visible strip crosses the circular store boundary at most once.
  int src = (v.first % slots) * b + (f.scroll % bandHeight) * scale;
  for (int y = 0; y < h; src = 0) {
    int rows = MIN(h - y, slots * b - src);
    [blit copyFromTexture:store
              sourceSlice:0
              sourceLevel:0
             sourceOrigin:MTLOriginMake(0, src, 0)
               sourceSize:MTLSizeMake(w, rows, 1)
                toTexture:target
         destinationSlice:0
         destinationLevel:0
        destinationOrigin:MTLOriginMake(0, y, 0)];
    y += rows;
  }
  [blit endEncoding];
  _submitted++;
  [cmd commit];
  [cmd waitUntilCompleted];
  _completed++;
  if (cmd.status != MTLCommandBufferStatusCompleted)
    return NO;
  [CATransaction begin];
  [CATransaction setDisableActions:YES];
  _layer.contentsScale = scale;
  _layer.bounds = CGRectMake(0, 0, f.width, f.height);
  _layer.contents = (__bridge id)target.iosurface;
  [CATransaction commit];
  return YES;
}
- (id)retainedBands { return store; }
- (void)stop {
  NSAssert(NSThread.isMainThread && !drawing, @"stop outside frame");
  _layer.contents = nil;
  [_layer removeFromSuperlayer];
  metadata = nil;
  store = nil;
  queue = nil;
}
@end
