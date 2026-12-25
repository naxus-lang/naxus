function nxHttpCancel(ticket) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  nxHttpRequest.pending?.get(ticket)?.cancel();
}
