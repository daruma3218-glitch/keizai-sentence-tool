// 画面離脱、再試行時の通信断、504の返事だけで時間が経った時。
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const code = fs.readFileSync(path.join(__dirname, "../static/studio-entry-recovery.js"), "utf8");

async function run(reason, total) {
  let clock = 0, reads = 0, listen;
  const request = {method: "GET", mode: "navigate", destination: "document",
    url: "https://test.invalid/", signal: {aborted:false}};
  const first = new Response("original", {status:504});
  const context = {
    URL,
    self: {location:{origin:"https://test.invalid"}, addEventListener: (_, fn) => {listen = fn;}},
    performance: {now: () => clock},
    setTimeout(fn, n) {
      clock += n;
      if (reason === "leave") request.signal.aborted = true;
      if (reason === "suspend") clock += 46000;
      fn();
    },
    async fetch(req) {
      assert.equal(req, request);
      if (++reads > 1) throw new Error("network outage");
      if (reason === "slow") clock += 47000;
      return first;
    },
  };
  vm.runInNewContext(code, context);
  let result;
  listen({request, respondWith: promise => {result = promise;}});
  assert.equal(await result, first);
  assert.equal(await first.text(), "original");
  assert.equal(reads, total);
}
(async () => {
  for (const mode of ["slow", "leave", "suspend", "offline"]) await run(mode, mode === "offline" ? 2 : 1);
  console.log("entry fallback 4 passed");
})().catch(e => { console.error(e); process.exitCode = 1; });
