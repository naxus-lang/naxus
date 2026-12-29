function nxHttpInt(ticket, row, key) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const value = nxHttpRequest.pending?.get(ticket)?.rows?.[row]?.[key];
  if (typeof value !== "bigint") throw new TypeError("Expected JSON integer: " + key);
  return value;
}
