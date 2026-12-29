// Test SDK adapter for the same private contract, using only platform APIs.
// No HTTP or WebSocket knowledge and no implementation of a hash or codec.
@import Foundation;
#include <CommonCrypto/CommonDigest.h>
#include "naxus_digest.h"

int nx_base64_valid_16(const char encoded[24]) {
  @autoreleasepool {
    NSData *input = [NSData dataWithBytes:encoded length:24];
    NSData *raw = [[NSData alloc] initWithBase64EncodedData:input options:0];
    return raw.length == 16 && [[raw base64EncodedDataWithOptions:0] isEqualToData:input];
  }
}

int nx_sha1_base64(const void *data, size_t length, char encoded[29]) {
  @autoreleasepool {
    unsigned char digest[CC_SHA1_DIGEST_LENGTH];
    if (length > UINT32_MAX || !CC_SHA1(data, (CC_LONG)length, digest)) return 0;
    NSData *raw = [NSData dataWithBytes:digest length:sizeof digest];
    NSData *result = [raw base64EncodedDataWithOptions:0];
    if (result.length != 28) return 0;
    [result getBytes:encoded length:28];
    encoded[28] = 0;
    return 1;
  }
}
