function nxHttpLength() {
  const frame = nxHttpRequest.frame;
  const capture = typeof nxHttpNumberSource === "function" ? nxHttpNumberSource : undefined;
  try {
    frame.data = (capture && nxHttpInternRows(frame.raw)) ?? JSON.parse(frame.raw, capture);
  } catch { return -1; }
  return Array.isArray(frame.data) ? frame.data.length : -1;
}
