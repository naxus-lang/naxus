function nxHttpStatus(ticket) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  return nxHttpRequest.pending?.get(ticket)?.status ?? 0n;
}
