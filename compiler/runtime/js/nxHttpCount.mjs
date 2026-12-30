function nxHttpCount(ticket) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  return nxHttpRequest.pending?.get(ticket)?.rows?.length ?? -1;
}
