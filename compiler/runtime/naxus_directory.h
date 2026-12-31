#pragma once
@import Foundation;

typedef NSArray<NSString *> * (^ReadNames)(NSURL *);
typedef void (^ReceiveNames)(NSArray<NSString *> *);

@interface NXDirectory : NSObject
- (instancetype)initWithFolder:(NSURL *)folder reader:(ReadNames)read receive:(ReceiveNames)receive;
- (void)start;
- (void)refresh;
- (void)stop;
@end

NSArray<NSString *> *nxRegularFiles(NSURL *folder);
