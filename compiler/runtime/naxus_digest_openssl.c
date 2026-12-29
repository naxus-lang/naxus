#include "naxus_digest.h"
#include <openssl/evp.h>
#include <string.h>

int nx_base64_valid_16(const char encoded[24]) {
  unsigned char decoded[24], check[25];
  return EVP_DecodeBlock(decoded, (const unsigned char *)encoded, 24) == 18 &&
         EVP_EncodeBlock(check, decoded, 16) == 24 && !memcmp(encoded, check, 24);
}

int nx_sha1_base64(const void *data, size_t length, char encoded[29]) {
  unsigned char hash[EVP_MAX_MD_SIZE];
  unsigned int n;
  return EVP_Digest(data, length, hash, &n, EVP_sha1(), NULL) && n == 20 &&
         EVP_EncodeBlock((unsigned char *)encoded, hash, n) == 28;
}
