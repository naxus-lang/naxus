// Declaration names are checked by the compiler. Capture the row now, before
// the request is queued or the form is edited again.
function nxJsonEnvelope(row, [key, names], modes) {
  const [omit, nil, value] = nxJsonEnvelopeRules;
  const fields = Object.create(null);
  for (let i = 0; i < names.length; i++) {
    if (!modes || modes[i] === value) fields[names[i]] = row[i];
    else if (modes[i] === nil) fields[names[i]] = null;
    else if (modes[i] !== omit) return "";
  }
  return JSON.stringify(key === null ? fields : {[key]: fields});
}
