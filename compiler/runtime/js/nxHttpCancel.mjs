function nxHttpCancel(id) {
  const job = nxHttpOpen.jobs.get(id);
  job.visible = 0;
  job.abort();
}
