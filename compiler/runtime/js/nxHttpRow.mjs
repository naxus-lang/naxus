function nxHttpRow(ticket, row) {
  if (!ticket) return;
  const data = nxHttpRequest.frame.data;
  return Array.isArray(data) ? data[row] : data;
}
