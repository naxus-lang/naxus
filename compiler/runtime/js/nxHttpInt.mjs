function nxHttpInt(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  if (!Number.isInteger(value)) throw new TypeError("Expected JSON integer: " + key);
  return value;
}
