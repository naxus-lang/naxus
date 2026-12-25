function nxHttpKind(ticket, row, key) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const value = nxHttpRequest.pending?.get(ticket)?.rows?.[row]?.[key];
  return Number.isSafeInteger(value) ? "int" : typeof value;
}
