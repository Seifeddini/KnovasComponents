import assert from "node:assert/strict";
import { createPublicKey, verify } from "node:crypto";
import { mkdtemp, readdir, readFile, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, beforeEach, test } from "node:test";
import { component, platformUrl, signingInput } from "../index.js";
import { handle } from "../mcp.js";

const SIGNATURE = "knv_sig_0123-4567-89AB-CDEF";
let server, platform, keyDir, seen, keys, answer;

// A Platform that checks each signature itself, as builder/signed.py does.
beforeEach(async () => {
  seen = []; keys = {}; answer = null;
  keyDir = await mkdtemp(path.join(tmpdir(), "knovas-sdk-"));
  server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const raw = Buffer.concat(chunks), body = JSON.parse(raw), h = request.headers;
    const what = request.url.split("/").pop();
    if (what === "register") keys[h["x-knovas-component"]] ??= body.public_key;
    const known = keys[h["x-knovas-component"]];
    let valid = what === "components";
    if (known) {
      const key = createPublicKey({ key: { kty: "OKP", crv: "Ed25519", x: known }, format: "jwk" });
      valid = verify(null, signingInput(h["x-knovas-component"], "POST", request.url, h["x-knovas-timestamp"],
        h["x-knovas-nonce"], raw), key, Buffer.from(h["x-knovas-signature"], "base64url"));
    }
    seen.push({ what, body, valid, auth: h.authorization });
    const [status, said] = answer ?? [valid ? 201 : 401,
      what === "components" ? { name: body.name, signature: SIGNATURE, token: "kcs_secret" } : {}];
    response.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(said));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  platform = `http://127.0.0.1:${server.address().port}`;
});
afterEach(() => new Promise((done) => server.close(done)));

const make = (more = {}) => component({
  name: "bexio-invoice-sync", signature: SIGNATURE, from: "bexio", to: "ingest-worker", platform, keyDir, token: "kcs_x", ...more,
});

test("a run gives back the work's result and reports it, signed and without its content", async () => {
  const sync = make();
  assert.equal(await sync.run({ iban: "CH93" }, async (p) => p.iban.length), 4);
  await sync.run("é", () => null);
  await sync.flush();
  assert.deepEqual(seen.map((s) => s.what), ["register", "calls", "calls"]);
  assert.ok(seen.every((s) => s.valid));
  const { duration_ms, ...first } = seen[1].body;
  assert.ok(Number.isInteger(duration_ms));
  assert.deepEqual(first, { source: "bexio", target: "ingest-worker", bytes: 15, ok: true });
  assert.equal(seen.filter((s) => s.body.bytes === 2).length, 1);
  assert.ok(!JSON.stringify(seen.slice(1)).includes("CH93"));
});

test("work that throws still throws, and is reported as failed", async () => {
  const sync = make();
  await assert.rejects(sync.run("x", () => { throw new Error("bexio is down"); }), /bexio is down/);
  await sync.flush();
  assert.equal(seen.at(-1).body.ok, false);
});

test("a Platform that refuses never fails the work", async () => {
  answer = [401, { code: "bad_signature", error: "no" }];
  const errors = [];
  const sync = make({ token: undefined, onReportError: (e) => { errors.push(e.code); throw new Error("handler"); } });
  assert.equal(await sync.run("x", () => 7), 7);
  await sync.flush();
  assert.deepEqual(errors, ["bad_signature"]);
});

test("the key is kept for its owner only, out of the repository, and is the same after a restart", async () => {
  for (const sync of [make(), make(), make({ token: undefined })]) await sync.run("x", () => 1).then(() => sync.flush());
  const file = path.join(keyDir, `${SIGNATURE}.pem`);
  assert.equal((await stat(file)).mode & 0o777, 0o600);
  assert.equal(await readFile(path.join(keyDir, ".gitignore"), "utf8"), "*\n");
  assert.deepEqual((await readdir(keyDir)).sort(), [".gitignore", `${SIGNATURE}.pem`]);
  assert.ok(seen.every((s) => s.valid));
});

test("two first starts at once share one key", async () => {
  const both = [make(), make()];
  await Promise.all(both.map((c) => c.run("x", () => 1)));
  await Promise.all(both.map((c) => c.flush()));
  assert.ok(seen.every((s) => s.valid));
});

test("what does not fit is refused at once", () => {
  assert.throws(() => make({ name: "Bexio Sync" }), /short key/);
  assert.throws(() => make({ to: "a/b" }), /short key/);
  assert.throws(() => make({ from: undefined, to: undefined }), /from or to/);
  assert.throws(() => make({ signature: "knv_sig_1" }), /signature/);
  assert.throws(() => platformUrl("http://knovas.example.ch"), /https/);
  assert.equal(platformUrl("https://knovas.example.ch/app/"), "https://knovas.example.ch/app");
});

test("MCP: create_component registers the key and keeps the token from the model", async () => {
  Object.assign(process.env, { KNOVAS_PLATFORM_URL: platform, KNOVAS_MCP_KEY: "kcm_k", KNOVAS_KEY_DIR: keyDir });
  const call = (args) => handle({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "create_component", arguments: args } });
  const text = (await call({ name: "jira-webhook-intake", purpose: "Tickets", from: "jira" })).result.content[0].text;
  assert.deepEqual(seen.map((s) => [s.what, s.valid]), [["components", true], ["register", true]]);
  assert.equal(seen[0].auth, "Bearer kcm_k");
  assert.ok(text.includes(SIGNATURE) && text.includes('from: "jira"') && text.includes('to: "knovas"'));
  assert.ok(!text.includes("kcs_secret") && !text.includes("kcm_k"));
  assert.equal((await call({ name: "Jira Intake", purpose: "x" })).result.isError, true);
  assert.equal(seen.length, 2);
});

test("MCP: the protocol around it", async () => {
  const start = await handle({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-03-26" } });
  assert.equal(start.result.protocolVersion, "2025-03-26");
  assert.equal(await handle({ jsonrpc: "2.0", method: "notifications/initialized" }), null);
  assert.equal((await handle({ jsonrpc: "2.0", id: 2, method: "tools/list" })).result.tools[0].name, "create_component");
  assert.equal((await handle({ jsonrpc: "2.0", id: 3, method: "nope" })).error.code, -32601);
});
