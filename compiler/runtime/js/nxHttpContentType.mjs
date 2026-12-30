function nxHttpContentType(separator) {
  return nxHttpRequest.frame.type?.split(separator, 1)[0].trim().toLowerCase() ?? "";
}
