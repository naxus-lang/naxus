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
console.log("Link snapshots, route identity, i64, alternative and shadowed patterns passed");
