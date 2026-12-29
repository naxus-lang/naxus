function nxHttpInt(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  if (typeof value !== "bigint") throw new TypeError("Expected JSON integer: " + key);
  return value;
}
