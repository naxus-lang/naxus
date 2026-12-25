// ADR 0088. Tag actual nodes across removals, including keys that return later.
{
  const state = observed[0], host = document.getElementById("search");
  const box = host.querySelector("input"), [query, count] = host.querySelectorAll("p");
  const nodes = new Map();
  const rows = () => [...host.querySelectorAll("li")].map(li => {
    if (!nodes.has(li)) nodes.set(li, String.fromCharCode(65 + nodes.size));
    return li.textContent + nodes.get(li);
  });
  const same = (value, expected) => {
    const json = v => JSON.stringify(v, (_, x) => typeof x === "bigint" ? Number(x) : x);
    if (json(value) !== json(expected)) throw Error(json({value, expected}));
  };
  const writes = [box, query.childNodes[1], count.childNodes[1], query];
  const take = () => writes.map(node => {
    const n = calls.get(node) || 0;
    calls.delete(node);
    return n;
  });
  same(rows(), ["東京A","京都B","大阪C"]);
  same(take(), [0,1,1,1]);
  box.focus();
  for (const [q, keys, names] of [
    ["京",[1,2],["東京A","京都B"]], ["大阪",[3],["大阪D"]],
    ["札幌",[],[]], ["",[1,2,3],["東京E","京都F","大阪G"]]
  ]) {
    const prior = rows(), actions = state.actions;
    state.order.length = 0;
    if (q) {
      typeValue.call(box, q);
      box.setSelectionRange(0, 1);
      box.dispatchEvent(new InputEvent("input", {isComposing:true}));
    } else host.lastElementChild.click();
    same(state.actions, actions + 1);
    same(state.snapshot(), [q,keys,keys.length]);
    same(state.order, [[0,false],[1,true],[2,true],[3,true]]);
    same(rows(), prior);
    await Promise.resolve();
    same(rows(), names);
    same([box.value,query.dataset.query,query.textContent,count.textContent],
         [q,q,"検索語「"+q+"」","検索結果 "+keys.length+" 件"]);
    if (!keys.length) same(host.querySelectorAll("p")[2].textContent, "該当する都市はありません。");
    same(take(), [q ? 0 : 1,1,1,1]);
    if (q) same([document.activeElement === box,box.selectionStart,box.selectionEnd], [true,0,1]);
    same(state.actions, actions + 1);
  }
  nxUnmount("search");
  const order = state.order.length;
  state.replay();
  same(state.snapshot(), ["京",[1,2],2]);
  await Promise.resolve();
  same([state.active.size,state.order.length,take()], [0,order,[0,0,0,0]]);
  nxUnmount("other");
  window.finished = true;
}
