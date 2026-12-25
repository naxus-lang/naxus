function nxHttpText(ticket, row, key) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const value = nxHttpRequest.pending?.get(ticket)?.rows?.[row]?.[key];
  if (typeof value !== "string") throw new TypeError("Expected JSON string: " + key);
  return value;
}
