// Keep the DOM's (target, type, callback) identity rule per instance,
// including when several instances listen to one external element.
function nxBound(c, method) {
  return {
    owner: c,
    invoke: () => method(c),
    listen(node, type) {
      if (!c.live) return;
      const bound = c.bound ??= [];
      if (bound.some(b => b.node === node && b.type === type && b.method === method)) return;
      nxListen(c, node, type, () => method(c));
      bound.push({node, type, method});
    }
  };
}
