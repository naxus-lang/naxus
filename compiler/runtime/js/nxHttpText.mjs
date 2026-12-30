function nxHttpText(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  if (typeof value !== "string") throw new TypeError("Expected JSON string: " + key);
  return value;
}
