// A checked link can only be hidden by a more specific pattern. Keep the
// candidate indices on the checked table, never a history of visited URLs.
function nxLinkCandidates(index) {
  const {parts, rank} = nxRoutes[index];
  const possible = [index];
  for (let k = 0; k < nxRoutes.length - 1; k++) {
    const route = nxRoutes[k];
    if (route.parts.length !== parts.length || route.rank <= rank) continue;
    if (parts.every((part, j) => part.startsWith(":") ||
        route.parts[j].startsWith(":") || route.parts[j] === part)) possible.push(k);
  }
  return possible;
}

function nxUpdateLink(last, slot, node, index, params, owner, snapshot) {
  // The immutable module table identifies a generation. Snapshot scalar
  // slots, not the application's tuple, which may be reused or replaced.
  const old = last[snapshot];
  if (old && old.table === nxRoutes && old.index === index && old.values.length === params.length) {
    let i = 0;
    while (i < params.length && params[i] === old.values[i]) i++;
    if (i === params.length) return;
  }
  const cache = nxRoutes.choices ??= [];
  const choices = cache[index] ??= nxLinkCandidates(index);
  nxAttribute(last, slot, node, "href", nxHref(index, params, choices), owner);
  last[snapshot] = {table: nxRoutes, index, values: params.slice()};
}
