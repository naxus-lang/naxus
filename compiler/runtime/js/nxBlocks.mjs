// A block owns only its embedded views. The component owns the scheduler
// and DI scope. A fragment is used only while creating a range.
function nxRegion(parent, before, create, row) {
  const host = document.createDocumentFragment();
  const v = {
    live: true, host, children: [], off: [], scopes: parent.scopes,
    component: parent.component ?? parent, row,
    attach() {
      const single = host.childNodes.length === 1 && host.firstChild.nodeType !== 8;
      if (!single) {
        host.prepend(document.createComment(""));
        host.append(document.createComment(""));
      }
      v.first = host.firstChild;
      v.last = host.lastChild;
      before.before(host);
      if (nxWatch) nxWatch("attach", v.token);
      v.off.push(() => {
        let node = v.first;
        while (node) {
          const next = node.nextSibling;
          node.remove();
          if (node === v.last) break;
          node = next;
        }
        if (nxWatch) nxWatch("remove", v.token);
      });
    }
  };
  if (nxWatch) v.token = nxWatch("region", parent.token, !!row);
  try {
    create(v, row);
    return v;
  } catch (error) {
    nxDestroy(v);
    throw error;
  }
}
