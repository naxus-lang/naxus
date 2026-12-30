function nxHttpSegment(value) {
  try { return encodeURIComponent(value); }
  catch (error) {
    if (error instanceof URIError) return "";
    throw error;
  }
}
