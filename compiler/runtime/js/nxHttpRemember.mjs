function nxHttpRemember(ticket, row, key, accepted, value) {
  const item = nxHttpRow(ticket, row);
  if (typeof item?.[key] === "symbol") item[key] = accepted ? value : NaN;
}
