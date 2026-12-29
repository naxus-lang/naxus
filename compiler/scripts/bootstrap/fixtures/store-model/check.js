{
  const {store, send, keys, failProjection} = captured;
  const [, , , rows, tags, current] = keys;
  const owner = {live:true,off:[]};
  const seen = [];
  store.select(rows).subscribe(owner, value => value[0][2].push("observer"));
  store.select(rows).subscribe(owner, value => seen.push(value));
  const expect = (actual, expected) => {
    const text = value => JSON.stringify(value, (_, v) => typeof v === "bigint" ? String(v) : v);
    if (text(actual) !== text(expected)) throw Error(text([actual,expected]));
  };
  const a = [7n,"first",["initial"]], b = [7n,"B",["initial"]], c = [8n,"C",["initial"]];
  expect(seen[0], [a,c,b]);
  expect(store.snapshot(tags), ["updated","first"]);
  expect(store.snapshot(current), [0n,"first",["initial"]]);
  const local = store.snapshot(rows);
  local[0][2].push("detached");
  send("none");
  expect(store.snapshot(rows), [a,c,b]);
  expect(seen.length, 1);
  for (const stage of ["action","selector"]) {
    failProjection(stage === "selector");
    let rejected = false;
    try { send("rollback",stage === "action"); }
    catch (error) { rejected = error.message === stage; }
    if (!rejected) throw Error("expected failure during " + stage);
    failProjection(false);
    expect(store.snapshot(rows), [a,c,b]);
    expect(store.snapshot(current), [0n,"first",["initial"]]);
    expect(seen.length, 1);
  }
  send("second");
  expect(seen.length, 2);
  expect(seen[1], [c,b]);
  expect(store.snapshot(current), [0n,"second",["initial"]]);
  expect(store.snapshot(keys[0]), "second");
  for (const off of owner.off) off();
  window.finished = true;
}
