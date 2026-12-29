function nxHttpRemember(ticket, row, key, accepted, value) {
  const item = nxHttpRequest.pending?.get(ticket)?.rows?.[row];
  if (typeof item?.[key] === "symbol") item[key] = accepted ? value : NaN;
}
