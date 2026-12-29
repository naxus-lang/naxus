function nxHttpSegment(value) {
  // URL resolution also treats percent-encoded dots as directory steps.
  if (value === "" || value === "." || value === "..") return "";
  // A broken UTF-16 input cannot identify a resource.
  try { return encodeURIComponent(value); }
  catch (error) {
    if (error instanceof URIError) return "";
    throw error;
  }
}
