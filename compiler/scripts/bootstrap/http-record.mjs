// Control completion order independently of the network. In particular, a
// transport may fulfill the old promise even after receiving an abort.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";

const source = readFileSync(process.argv[3], "utf8");
const entry = source.slice(source.lastIndexOf("function main()"));
const method = marker => {
  const call = entry.split("\n").find(line => line.includes("(" + JSON.stringify(marker)));
  assert.ok(call, marker);
  return call.match(/(m\d+|nxHttpQueryPart)\(/)[1];
};
const ids = ["READ", "WRITE", "HEADERS", 101, 102, 103, 104, 105, "SEGMENT", "QUERY", "METRIC"].map(method);
const [counter] = [...source.matchAll(/^let (v\d+) = 0;$/gm)].map(m => m[1]);
assert.ok(counter);
const env = {baseURI: "https://local.invalid/editor", cookie: ""};
const timers = new Map();
const schedule = (fn, ms) => { assert.equal(ms, 15000); timers.set(fn, ms); return fn; };
const pending = [];
const fetch = (url, options) => new Promise((resolve, reject) => pending.push({url, options, resolve, reject}));
const tick = () => new Promise(resolve => setImmediate(resolve));
let parses = 0;
const json = {stringify: JSON.stringify, parse(raw) { ++parses; return JSON.parse(raw); }};
const [request, plainWrite, extendedWrite, cancel, status, body, mime, count, segment, query, anonymous, jobs, setNext, channel] =
    Function("fetch", "JSON", "document", "location", "setTimeout", "clearTimeout",
      source.slice(0, source.lastIndexOf("function main()")) +
      "\nreturn [" + ids.join(",") + ", () => nxHttpOpen.jobs, n => " + counter + " = n, nxHttpRequest];")(
      fetch, json, env, new URL(env.baseURI), schedule, timer => timers.delete(timer));
const [decode, envelope] = Function("JSON",
    ["nxJsonRecordRules", "nxJsonRecord", "nxJsonEnvelopeRules", "nxJsonEnvelope"].map(
        name => readFileSync(join(process.argv[2], name + ".mjs"), "utf8")).join("\n") +
    "\nreturn [nxJsonRecord,nxJsonEnvelope];")(json);
const owner = {live: true, off: [], changes: 0, invalidate() { ++this.changes; }};
let calls = 0;
const start = callback => request("GET", "/demo", "", {owner, invoke() { ++calls; callback(); }});
const clean = ticket => {
  assert.equal(jobs().size, 0);
  assert.equal(owner.off.length, 0);
  assert.equal(timers.size, 0);
  assert.equal(body(ticket), "");
  assert.equal(mime(ticket), "");
  assert.equal(status(ticket), 0);
};
const never = () => assert.fail("cancelled completion");
setNext(2147483647);
const first = start(never);
assert.equal(first, 1);
setNext(2147483647);
const second = start(never);
assert.equal(second, 2);
cancel(first);
cancel(second);
const skipped = start(never);
cancel(skipped);
cancel(skipped);
await tick();
assert.equal(pending.length, 0);
clean(skipped);
const old = start(never);
await tick();
const stale = pending.shift();
cancel(old);
assert.ok(stale.options.signal.aborted);
clean(old);
const raw = '{"names":["a","b"]}';
const reply = () => new Response(raw, {headers: {"Content-Type": "Application/JSON ; charset=utf-8"}});
// A delayed response for a cancelled request must not consume a reused ticket.
setNext(old - 1);
let record;
const current = start(() => {
  assert.equal(status(current), 200);
  assert.equal(mime(current), "application/json");
  assert.equal(body(current), raw);
  assert.equal(parses, 0);
  record = decode(body(current), ["names"]).value;
  assert.equal(parses, 1);
});
assert.equal(current, old);
await tick();
stale.resolve(reply());
await tick();
assert.equal(calls, 0);
assert.equal(jobs().size, 1);
pending.shift().resolve(reply());
await tick();
clean(current);
clean(old);
assert.deepEqual(record, [["a","b"]]);
assert.equal(calls, 1);
assert.equal(owner.changes, 1);
const legacy = start(() => {
  assert.equal(count(legacy), 1);
  assert.equal(count(legacy), 1);
  assert.equal(parses, 2);
});
await tick();
pending.shift().resolve(reply());
await tick();
clean(legacy);
const disposed = start(never);
await tick();
owner.live = false;
owner.off[0]();
pending.shift().resolve(reply());
await tick();
clean(disposed);
assert.equal(start(never), 0);
assert.equal(calls, 2);
assert.equal(owner.changes, 2);
console.log("One parse, lazy rows, ticket cleanup, skipped, repeated and late cancellation OK");

const malformed = '{"names":';
const other = request("GET", "/demo", "", () => {
  assert.equal(status(other), 422);
  assert.equal(body(other), malformed);
  assert.equal(mime(other), "application/json");
  assert.equal(count(other), -1);
  assert.equal(parses, 2);
});
await tick();
pending.shift().resolve(new Response(malformed, {status: 422, headers: {"Content-Type": "application/json"}}));
await tick();
clean(other);
console.log("Error status, media type and raw error body scoped to the callback OK");

// No request is enqueued without a single same-origin CSRF token. A late
// transport completion cannot reach a cancelled writer, even if fetch resolves.
const write = (...args) => (args.length === 4 ? plainWrite : extendedWrite)(...args);
const stop = cancel;
const shape = ["entry", ["name", "labels"]];
const draft = ['<a>"\n', ["日本語", "𠮷"]];
const payload = envelope(draft, shape);
draft[1].push("later");
assert.deepEqual(JSON.parse(payload), {entry:{name:draft[0], labels:["日本語","𠮷"]}});
for (const cookie of ["", "XSRF-TOKEN=", "XSRF-TOKEN=x; XSRF-TOKEN=y", "XSRF-TOKEN=a\nb"]) {
  env.cookie = cookie;
  assert.equal(write("POST", "/entry", payload, never), 0);
}
env.cookie = "other=x; XSRF-TOKEN=abc=def";
assert.equal(write("GET", "/entry", "", never), 0);
assert.equal(write("POST", "//other.invalid/entry", payload, never), 0);
assert.equal(write("POST", "https://a@local.invalid/entry", payload, never), 0);
const immediate = write("POST", "/entry", payload, never);
stop(immediate);
await tick();
assert.equal(pending.length, 0);
for (const value of [payload, "{}", ""]) {
  const id = write("POST", "/entry", value, never);
  assert.ok(id > 0);
  await tick();
  const {options, resolve} = pending.shift();
  assert.equal(options.method, "POST");
  assert.equal(options.credentials, "same-origin");
  assert.equal(options.redirect, "error");
  assert.equal(options.headers["x-xsrf-token"], "abc=def");
  assert.equal(options.headers["Content-Type"], value ? "application/json" : undefined);
  assert.equal(options.body, value || undefined);
  stop(id);
  stop(id);
  assert.equal(options.signal.aborted, true);
  resolve(new Response(payload, {status:201}));
  await tick();
  assert.equal(jobs().size, 0);
}
console.log("Envelope snapshot, XSRF scope, absent body, aborted POST and late completion OK");

assert.equal(segment("\ud800"), "");
assert.equal(segment("日 /+%2F"), "%E6%97%A5%20%2F%2B%252F");
for (const dot of ["", ".", ".."]) {
  assert.equal(segment(dot), "");
  assert.equal(query(dot), dot);
}
const partial = envelope(["", "ignored"], shape, ["value", "omit"]);
assert.equal(partial, '{"entry":{"name":""}}');
assert.equal(envelope(["a", "b"], shape, ["invalid", "null"]), "");
for (const [method, data] of [["PUT", partial], ["DELETE", ""]]) {
  assert.equal(write(method, "//other.invalid/a", data, never), 0);
  const skipped = write(method, "/a", data, never);
  stop(skipped);
  await tick();
  assert.equal(pending.length, 0);
  const ticket = write(method, "/a", data, never);
  await tick();
  const {options, resolve} = pending.shift();
  assert.equal(options.body, data || undefined);
  assert.equal(options.headers["Content-Type"], data ? "application/json" : undefined);
  stop(ticket);
  stop(ticket);
  assert.ok(options.signal.aborted);
  resolve(new Response(data || null, {status: data ? 200 : 204}));
  await tick();
  assert.equal(jobs().size, 0);
}
console.log("PUT/DELETE before send, cross-origin refusal, double cancel and late completion OK");

// Extended writes have the same cancellation and CSRF behavior. Optional
// fields must not override the transport or each other, even in mixed case.
for (const [name, value, second = "", other = ""] of [
  ["Key", "value"], ["X-Test", "a", "x-test", "b"], ["Cookie", "abc"], ["x-Xsrf-token", "other"],
  ["content-type", "text/plain"], ["Host", "elsewhere"], ["Sec-Fetch-Site", "other"],
  ["X-Test", "a\nb"], ["X-Test", ""], ["", "unexpected"], ["X:Test", "x"]
]) {
  assert.equal(write("PUT", "/entry", payload, name, value, second, other, never), 0);
}
assert.equal(write("PUT", "//other.invalid", payload, "X-Test", "yes", "", "", never), 0);
const extended = write("PUT", "/entry", payload, "X-Test", "yes", "X-Number", "2", never);
await tick();
assert.equal(pending.length, 1);
const exchange = pending.shift();
assert.equal(exchange.options.headers["x-test"], "yes");
assert.equal(exchange.options.headers["x-number"], "2");
assert.equal(exchange.options.headers["x-xsrf-token"], "abc=def");
stop(extended);
exchange.resolve(new Response("late"));
await tick();
assert.equal(jobs().size, 0);

const memory = new Map();
const tab = {
  getItem: k => memory.get(k) ?? null,
  setItem: (k,v) => memory.set(k,v),
  removeItem: k => memory.delete(k)
};
let clock = 100;
const bindings = ["nxSessionWrite", "nxSessionRead", "nxSessionRemove", "nxRandomUuid"];
const [save, load, remove, uuid] = Function("sessionStorage", "Date",
    bindings.map(name => readFileSync(join(process.argv[2], name + ".mjs"), "utf8")).join("\n") +
    "\nreturn [" + bindings.join(",") + "];")(tab, {now:()=>clock});
assert.notEqual(uuid(), uuid());
assert.equal(save("draft","日本語",0n), false);
assert.equal(save("draft","日本語",10n), true);
clock = 109;
assert.equal(load("draft"), "日本語");
clock = 110;
assert.equal(load("draft"), "");
assert.equal(memory.size, 0);
assert.equal(save("draft","test",10n), true);
remove("draft");
assert.equal(load("draft"), "");
tab.setItem = () => { throw new Error("quota"); };
assert.equal(save("draft","test",1n), false);
console.log("Extra write headers, UUID, tab-local expiry, removal and quota OK");

// Late success after a network failure, or even a host ignoring abort, must
// not reopen the result. Use the real timer registration with a virtual clock.
for (const [kind, code, text, rows] of [
  ["success", 200, '{"a":1,"a":2}', 1],
  ["non-success", 401, '{"error":"closed"}', -1],
  ["malformed", 200, '{"a":', -1],
  ["network", 0, "", -1],
  ["read", 0, "", -1],
  ["timeout", 0, "", -1]
]) {
  let hits = 0;
  const id = request("GET", "/load", "discard", () => {
    ++hits;
    assert.equal(status(id), code);
    assert.equal(body(id), text);
    assert.equal(count(id), rows);
    assert.equal(count(id), rows);
  });
  await tick();
  const item = pending.shift();
  assert.equal(status(id), 0);
  assert.equal(body(id), "");
  assert.equal(count(id), -1);
  const options = item.options;
  assert.equal(options.body, undefined);
  assert.equal(options.mode, "same-origin");
  assert.equal(options.cache, "no-store");
  assert.equal(options.redirect, "error");
  assert.equal(options.credentials, "same-origin");
  assert.equal(options.headers["x-xsrf-token"], undefined);
  if (kind === "timeout") {
    const [fire] = timers.keys();
    fire();
    assert.ok(options.signal.aborted);
    item.resolve(reply());
    fire();
  } else if (kind === "network") item.reject(Error("offline"));
  else if (kind === "read") item.resolve({status: 200, text: () => Promise.reject(Error("read"))});
  else item.resolve(new Response(text, {status: code}));
  await tick();
  assert.equal(hits, 1, kind);
  clean(id);
}
const metric = anonymous("/_analytics", "ja HomeRoute", never);
await tick();
const privatePost = pending.shift();
assert.equal(privatePost.url, "/_analytics");
assert.equal(privatePost.options.method, "POST");
assert.equal(privatePost.options.body, "ja HomeRoute");
assert.equal(privatePost.options.mode, "same-origin");
assert.equal(privatePost.options.credentials, "omit");
assert.equal(privatePost.options.referrerPolicy, "no-referrer");
assert.equal(privatePost.options.redirect, "error");
assert.deepEqual(privatePost.options.headers, {});
cancel(metric);
clean(metric);
const head = request("HEAD", "/demo", "discard", never);
await tick();
assert.equal(pending.shift().options.body, undefined);
cancel(head);
clean(head);

// Reentrant delivery tests both suspension and restoration. Opening a third
// request must not change which response can be seen in the outer callback.
const initial = channel.initial = [];
assert.equal(write("POST", "/a", "{}", never), 0);
assert.equal(request("PUT", "/a", "{}", never), 0);
assert.equal(request("HEAD", "/a", "", never), 0);
assert.equal(anonymous("/_analytics", "", never), 0);
let inside, hits = 0;
const outer = request("GET", "/a", "", () => {
  ++hits;
  assert.equal(body(outer), '{"a":1}');
  assert.equal(count(outer), 1);
  initial.shift().reply(202, "[]", "application/json");
  assert.equal(status(outer), 200);
  assert.equal(count(outer), 1);
  assert.equal(status(inside), 0);
  const third = request("GET", "/c", "", never);
  assert.equal(status(third), 0);
  cancel(third);
  assert.equal(body(outer), '{"a":1}');
  cancel(outer);
  assert.equal(status(outer), 0);
  assert.equal(count(outer), -1);
});
inside = request("GET", "/b", "", () => {
  ++hits;
  assert.equal(status(outer), 0);
  assert.equal(body(outer), "");
  assert.equal(status(inside), 202);
  assert.equal(count(inside), 0);
});
await tick();
initial.shift().reply(200, '{"a":1}', "application/json");
assert.equal(hits, 2);
clean(outer);
clean(inside);
// Cancelling the suspended outer request also hides its result on return.
const suspended = request("GET", "/outer", "", () => {
  assert.equal(status(suspended), 200);
  initial.shift().reply(201, "[]", "");
  assert.equal(status(suspended), 0);
  assert.equal(body(suspended), "");
});
const nested = request("GET", "/inner", "", () => {
  cancel(suspended);
  assert.equal(status(nested), 201);
});
await tick();
initial.shift().reply(200, "{}", "");
clean(suspended);
clean(nested);
const broken = request("GET", "/d", "", () => { throw Error("callback"); });
await tick();
assert.throws(() => initial.shift().reply(200, "{}", ""), /callback/);
clean(broken);
delete channel.initial;
console.log("Status, raw duplicates, malformed JSON, network, timeout, nested and throwing callbacks OK");
