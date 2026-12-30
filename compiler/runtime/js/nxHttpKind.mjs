function nxHttpKind(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  if (typeof value === "symbol") return ""; // First numeric access.
  return Number.isInteger(value) ? "int" : typeof value;
}
