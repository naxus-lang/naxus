#import "naxus_directory.h"
#include "naxus_string.h"

// SDK implementation of @naxus/io/io-ffi. The operation, its borrowed names
// and all cleanup stay on one worker. No callbacks into the Naxus event loop.
typedef struct IoFile IoFile;
extern IoFile *nx_io_list(const NaxusString *path);
extern int64_t nx_io_error(const IoFile *file);
extern int64_t nx_io_size(const IoFile *file);
extern int64_t nx_io_entry_kind(const IoFile *file, int64_t index);
extern const NaxusString *nx_io_entry_name(const IoFile *file, int64_t index);
extern void nx_io_release(IoFile *file);

NSArray<NSString *> *nxRegularFiles(NSURL *folder) {
  const char *path = folder.fileSystemRepresentation;
  if (!path)
    return nil;
  NaxusString arg = {path, strlen(path)};
  IoFile *file = nx_io_list(&arg);
  NSMutableArray *names = nx_io_error(file) ? nil : [NSMutableArray array];
  int64_t count = nx_io_size(file);
  for (int64_t i = 0; names && i < count; ++i) {
    if (nx_io_entry_kind(file, i) != 1)
      continue;
    const NaxusString *entry = nx_io_entry_name(file, i);
    NSString *name = [[NSString alloc] initWithBytes:entry->data
                                              length:entry->len
                                            encoding:NSUTF8StringEncoding];
    if (name)
      [names addObject:name];
  }
  nx_io_release(file);
  return [names copy];
}

@implementation NXDirectory {
  NSURL *_folder;
  dispatch_queue_t _worker;
  ReadNames _read;
  ReceiveNames _receive;
  NSTimer *_timer;
  BOOL _busy, _again;
}

- (instancetype)initWithFolder:(NSURL *)folder reader:(ReadNames)read receive:(ReceiveNames)receive {
  if ((self = [super init])) {
    _folder = folder;
    _worker = dispatch_queue_create("naxus.desktop-folder", DISPATCH_QUEUE_SERIAL);
    _read = [read copy];
    _receive = [receive copy];
  }
  return self;
}

- (void)start {
  __weak NXDirectory *owner = self;
  _timer = [NSTimer timerWithTimeInterval:2
                                  repeats:YES
                                    block:^(NSTimer *timer) {
                                      (void)timer;
                                      NXDirectory *directory = owner;
                                      if (directory && !directory->_busy)
                                        [directory refresh];
                                    }];
  [NSRunLoop.mainRunLoop addTimer:_timer forMode:NSRunLoopCommonModes];
  [self refresh];
}

// Only the main thread mutates this state. At most one read and one
// follow-up are needed, even after several saves in a row.
- (void)refresh {
  if (!_receive)
    return;
  if (_busy) {
    _again = YES;
    return;
  }
  _busy = YES;
  NSURL *folder = _folder;
  ReadNames read = _read;
  __weak NXDirectory *owner = self;
  dispatch_async(_worker, ^{
    @autoreleasepool {
      NSArray *names = read(folder);
      dispatch_async(dispatch_get_main_queue(), ^{
        [owner finish:names];
      });
    }
  });
}

- (void)finish:(NSArray *)names {
  _busy = NO;
  if (!_receive)
    return;
  if (_again) {
    _again = NO;
    [self refresh];
  } else {
    _receive(names);
  }
}

- (void)stop {
  [_timer invalidate];
  _timer = nil;
  _receive = nil;
  _again = NO;
  // A running SDK call never waits for the UI. Join only at shutdown,
  // after detaching the receiver. Any queued completion is now harmless.
  dispatch_sync(_worker, ^{
                });
}
@end
