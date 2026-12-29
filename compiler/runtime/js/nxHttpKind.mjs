function nxHttpKind(ticket, row, key) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const value = nxHttpRequest.pending?.get(ticket)?.rows?.[row]?.[key];
  return typeof value === "bigint" ? "int" : typeof value;
}
