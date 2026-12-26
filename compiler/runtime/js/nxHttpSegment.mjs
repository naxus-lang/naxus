function nxHttpSegment(value) {
  // A broken UTF-16 input cannot identify a resource.
  try { return encodeURIComponent(value); }
  catch (error) {
    if (error instanceof URIError) return "";
    throw error;
  }
}
