#import "directory.h"

NSArray<NSString *> *nxReadTextNames(NSURL *folder) {
  NSArray *files = nxRegularFiles(folder);
  NSMutableArray *names = files ? [NSMutableArray array] : nil;
  for (NSString *name in files)
    if (![name hasPrefix:@"."] && [name.pathExtension.lowercaseString isEqual:@"txt"])
      [names addObject:name];
  return [names copy];
}
