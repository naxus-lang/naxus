async function testSearch(cases) {
  for (const [query, ids] of cases) {
    const previous = get('[role="status"]').textContent;
    edit(query);
    await 0;
    const status = get('[role="status"]');
    same(status.textContent, "検索結果 " + ids.length + " 件");
    same(inside(status), Number(previous !== status.textContent));
    same(inside(get("app-examples")), 0);
    same(inside(get("header")), 0);
    same(get("ul") ? rows.get(get("ul")) : [], ids.map(String));
    same(root.querySelectorAll("li").length, ids.length);
    if (!ids.length) check(get("app-search").textContent.includes("該当する記事はありません"), "missing empty state");
  }
  get("app-search button").click();
  await 0;
  same(input().value, "");
  const list = get("ul"), [first, second] = list.children;
  edit("Store 一覧");
  await 0;
  check(list === get("ul") && list.firstElementChild === second && list.lastElementChild === first, "keyed order");
  same(second.querySelector("strong").textContent, "Store 入門");
  edit("一覧 Store");
  await 0;
  check(list.firstElementChild === first && list.lastElementChild === second, "stable tie");
  same(inside(get('[role="status"]')), 0);
  const count = queries.length;
  edit("一覧 Store");
  await 0;
  same([queries.length, writes.length], [count, 0]);
  duplicate = true;
  let error;
  try {
    edit("Store");
    nxFlush();
  } catch (e) { error = String(e); }
  finally { duplicate = false; }
  check(error?.includes("Duplicate track key 2"), error || "missing duplicate key");
  check(list.firstElementChild === first && list.lastElementChild === second, "partial update");
  edit("store 一覧");
  await 0;
  check(list.firstElementChild === second, "failed to recover");
}
