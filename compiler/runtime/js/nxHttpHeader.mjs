function nxHttpHeader(id, name, value) {
  nxHttpOpen.jobs.get(id).headers[name] = value;
}
