function nxHttpCount(ticket) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  return BigInt(nxHttpRequest.pending?.get(ticket)?.rows?.length ?? -1);
}
