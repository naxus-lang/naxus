// Evaluate only SDK sources. No generated application is parsed or rewritten.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {createContext, runInContext} from "node:vm";

const ctx = createContext({nxWatch: null});
for (const file of ["runtime/js/nxAttribute", "packages/@naxus/router/router", "packages/@naxus/router/link"]) {
  runInContext(readFileSync(join(process.argv[2], file + ".mjs"), "utf8"), ctx);
}
let calls = 0;
const match = ctx.nxMatch;
ctx.nxMatch = (...args) => { calls++; return match(...args); };
const last = [];
const writes = [];
const anchor = {setAttribute(key, value) { assert.equal(key, "href"); writes.push(value); }};
function routes(...extra) {
  ctx.nxRoutes = ["/a/:s1/:l0", "/b/:s1/:l0", ...extra, ""].map(path => ctx.nxPattern([path, null]));
}
function update(index, params) {
  ctx.nxUpdateLink(last, 0, anchor, index, params, {}, 1);
}
routes();
const tuple = [9007199254740993n, "a.b"];
update(0, tuple);
update(0, tuple.slice());
assert.equal(calls, 1);
tuple[0]--;
update(0, tuple);
tuple[1] = "fixed";
update(0, tuple);
update(1, tuple);
assert.deepEqual(writes, ["/a/a%2Eb/9007199254740993", "/a/a%2Eb/9007199254740992",
                           "/a/fixed/9007199254740992", "/b/fixed/9007199254740992"]);
assert.equal(calls, 4);
routes("/b/fixed/:l0");
for (let i = 0; i < 2; i++) assert.throws(() => update(1, tuple), /Shadowed route/);
assert.throws(() => update(1, [1n, ".."]), /Invalid route segment/);
assert.equal(calls, 6);
assert.equal(writes.length, 4);
routes("/b/:s1/:l0");
update(1, tuple);
update(2, tuple);
assert.equal(calls, 8);
assert.equal(writes.length, 4);
// Reusing individual route descriptors across generations must also
// invalidate the candidate list, even when the destination is unchanged.
ctx.nxRoutes = [...ctx.nxRoutes.slice(0, -1), ctx.nxPattern(["/b/fixed/:l0", null]), ctx.nxRoutes.at(-1)];
assert.throws(() => update(2, tuple), /Shadowed route/);
assert.equal(calls, 9);
assert.equal(writes.length, 4);
console.log("Link snapshots, route identity, i64, alternative and shadowed patterns passed");

// Keep a request in flight while a more recent navigation wins. The slow
// result must not push a second history entry or replace the active route.
for (const guarded of [true, false]) {
  const location = new URL("https://example.invalid/");
  const history = {
    pushes: [], state: null,
    replaceState(state, _, url) { this.state = state; location.href = url; },
    pushState(...args) { this.replaceState(...args); this.pushes.push(location.pathname); },
  };
  const nav = createContext({location, history, nxPages: []});
  const policy = guarded ? "nxGuards" : "nxNavigation";
  for (const file of ["runtime/js/nxHistory", "runtime/js/" + policy, "packages/@naxus/router/router",
                      "packages/@naxus/router/lazy"]) {
    runInContext(readFileSync(join(process.argv[2], file + ".mjs"), "utf8"), nav);
  }
  const loads = [];
  let release;
  function page(name, parent, eager, wait) {
    const create = () => {};
    create.load = () => {
      loads.push(name);
      delete create.load;
      if (wait) return new Promise(resolve => { release = resolve; });
      return Promise.resolve();
    };
    nav.nxPage(parent, create, 1, eager);
    return nav.nxPages.at(-1);
  }
  const home = page("home", null, false);
  page("initial", null, true);
  const slow = page("slow", null, false, true);
  page("child", slow, true);
  const fast = page("fast", null, false);
  const blocked = page("blocked", null, false);
  let checks = 0;
  blocked.canActivate = [() => { checks++; return false; }];
  nav.nxRoutes = [["/", home.create, home], ["/slow", slow.create, slow], ["/fast", fast.create, fast],
                  ["/blocked", blocked.create, blocked], ["", null]].map(nav.nxPattern);
  await nav.nxScreens(nav.nxPages);
  assert.deepEqual(loads, ["initial", "home"]);
  assert.equal(nav.nxHref(3, []), "/blocked");
  assert.equal(checks, 0);
  if (guarded) {
    nav.nxVisit(new URL("/blocked", location), false);
    assert.equal(checks, 1);
    assert.deepEqual(loads, ["initial", "home"]);
  }
  nav.nxVisit(new URL("/slow", location), false);
  assert.deepEqual(loads, ["initial", "home", "slow", "child"]);
  assert.equal(location.pathname, "/");
  nav.nxVisit(new URL("/fast", location), false);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(history.pushes, ["/fast"]);
  release();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(history.pushes, ["/fast"]);
  assert.equal(nav.nxInitialRoute().route.path, "/fast");
  // An unavailable module must preserve both the current view and the URL.
  // Simulate a browser traversal to a route never loaded in this document.
  slow.create.load = () => Promise.reject(Error("Unavailable module"));
  await assert.rejects(nav.nxVisit(new URL("/slow", location), false), /Unavailable module/);
  assert.equal(location.pathname, "/fast");
  location.pathname = "/slow";
  await assert.rejects(nav.nxPop(), /Unavailable module/);
  assert.equal(location.pathname, "/fast");
  assert.equal(nav.nxInitialRoute().route.path, "/fast");
  assert.deepEqual(history.pushes, ["/fast"]);
}
console.log("Deferred groups, denied routes and superseded navigations passed");
