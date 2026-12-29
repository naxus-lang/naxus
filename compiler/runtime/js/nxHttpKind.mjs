function nxHttpKind(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  if (typeof value === "symbol") return ""; // First numeric access.
  return typeof value === "bigint" ? "int" : typeof value;
}
