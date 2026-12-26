// @knovas/sdk: signed components (BB-01). The contract is in the Platform's builder/signed.py.
//
// A component makes its own Ed25519 key where it runs, registers the public half once with a one-time token, and
// signs a report of each call: where data came from, where it went, how much, how long, whether it worked. The data
// itself is never sent to the Platform, and a report that fails never fails the call it is about.
import { createHash, createPrivateKey, createPublicKey, generateKeyPairSync, randomBytes, sign } from "node:crypto";
import { link, mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import path from "node:path";

const API = "/api/connectors/v1/signed";
const KEY = /^[a-z0-9][a-z0-9._-]{0,60}$/;
const SIGNATURE = /^knv_sig_[0-9A-F]{4}(-[0-9A-F]{4}){3}$/;
const LOCAL = new Set(["localhost", "127.0.0.1", "[::1]"]);
const MAX_WAITING = 1000;

export class KnovasError extends Error {
  constructor(message, code, status) {
    super(message);
    this.name = "KnovasError";
    this.code = code;
    this.status = status;
  }
}

/** The Platform's address without a trailing slash; only https, or http on this machine. */
export function platformUrl(value = process.env.KNOVAS_PLATFORM_URL) {
  if (!value) throw new KnovasError("KNOVAS_PLATFORM_URL is not set", "no_platform");
  const url = new URL(value);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && LOCAL.has(url.hostname))) {
    throw new KnovasError("the Platform's address must start with https://", "not_https");
  }
  return (url.origin + url.pathname).replace(/\/+$/, "");
}

export function keyFolder(value = process.env.KNOVAS_KEY_DIR) {
  return path.resolve(value || ".knovas");
}

/** The bytes a signature is over. */
export function signingInput(component, method, route, timestamp, nonce, body) {
  const digest = createHash("sha256").update(body).digest("hex");
  return Buffer.from(["knovas-component-v1", component, method, route, timestamp, nonce, digest].join("\n"), "utf8");
}

export function signedHeaders(component, privateKey, route, body) {
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = randomBytes(18).toString("base64url");
  return {
    "Content-Type": "application/json",
    "X-Knovas-Component": component,
    "X-Knovas-Timestamp": timestamp,
    "X-Knovas-Nonce": nonce,
    "X-Knovas-Signature": sign(null, signingInput(component, "POST", route, timestamp, nonce, body), privateKey)
      .toString("base64url"),
  };
}

/** POST to the Platform; its answer, or a KnovasError with its code. Redirects are not followed. */
export async function post(platform, route, body, headers) {
  const response = await fetch(platform + route, {
    method: "POST", body, headers, redirect: "error", signal: AbortSignal.timeout(10_000),
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new KnovasError(answer.error || `the Platform answered ${response.status}`, answer.code, response.status);
  }
  return answer;
}

async function readOrMakeKey(folder, signature) {
  const file = path.join(folder, `${signature}.pem`);
  const read = async () => createPrivateKey(await readFile(file, "utf8"));
  try {
    return await read();
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  await mkdir(folder, { recursive: true, mode: 0o700 });
  // Nothing in this folder belongs in a repository.
  await writeFile(path.join(folder, ".gitignore"), "*\n", { flag: "wx" }).catch((error) => {
    if (error.code !== "EEXIST") throw error;
  });
  const { privateKey } = generateKeyPairSync("ed25519");
  // Written aside and linked into place: of two starts at once both end up with the same whole key.
  const draft = `${file}.${randomBytes(6).toString("hex")}`;
  await writeFile(draft, privateKey.export({ type: "pkcs8", format: "pem" }), { mode: 0o600, flag: "wx" });
  try {
    await link(draft, file);
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
  } finally {
    await unlink(draft);
  }
  return read();
}

/** Make (or read) the component's key and register its public half with the one-time token. */
export async function register({ signature, token, platform, keyDir }) {
  if (!SIGNATURE.test(signature)) throw new KnovasError("signature: knv_sig_XXXX-XXXX-XXXX-XXXX", "signature");
  const privateKey = await readOrMakeKey(keyFolder(keyDir), signature);
  const publicKey = createPublicKey(privateKey).export({ format: "jwk" }).x;
  const body = JSON.stringify({ token, public_key: publicKey });
  return post(platformUrl(platform), `${API}/register`, body,
    signedHeaders(signature, privateKey, `${API}/register`, body));
}

function sizeOf(payload) {
  if (payload === undefined || payload === null) return 0;
  if (typeof payload === "string") return Buffer.byteLength(payload);
  if (payload instanceof ArrayBuffer || ArrayBuffer.isView(payload)) return payload.byteLength;
  try {
    return Buffer.byteLength(JSON.stringify(payload) ?? "");
  } catch {
    return 0;                                 // not countable (a cycle, a BigInt): the call itself is still reported
  }
}

/**
 * A signed component. `from` and `to` name what it reads from and writes to, as short keys.
 * The first run registers its key when KNOVAS_COMPONENT_TOKEN holds its one-time token.
 */
export function component({ name, signature, from, to, platform, keyDir, token, onReportError }) {
  if (!KEY.test(name ?? "")) throw new KnovasError("name: a short key such as bexio-invoice-sync", "name");
  if (!SIGNATURE.test(signature ?? "")) throw new KnovasError("signature: knv_sig_XXXX-XXXX-XXXX-XXXX", "signature");
  for (const peer of [from, to]) {
    if (peer !== undefined && !KEY.test(peer)) throw new KnovasError(`«${peer}»: a short key such as ingest-worker`, "peer");
  }
  if (from === undefined && to === undefined) throw new KnovasError("from or to is needed", "peer");
  const address = platformUrl(platform);
  const waiting = new Set();
  let ready = null;
  let warned = false;

  async function prepare() {
    const given = token ?? process.env.KNOVAS_COMPONENT_TOKEN;
    const privateKey = await readOrMakeKey(keyFolder(keyDir), signature);
    if (given) {
      // Left in the environment after the first start, the token is used up: the same key is then simply confirmed.
      await register({ signature, token: given, platform: address, keyDir });
    }
    return privateKey;
  }
  async function report(call) {
    ready ??= prepare().catch((error) => { ready = null; throw error; });
    const privateKey = await ready;
    const body = JSON.stringify(call);
    await post(address, `${API}/calls`, body, signedHeaders(signature, privateKey, `${API}/calls`, body));
  }
  function failed(error) {
    if (onReportError) {
      try { onReportError(error); } catch { /* the caller's handler must not break the component */ }
    } else if (!warned) {
      warned = true;
      console.warn(`knovas: ${name} could not report its traffic (${error.code || error.name}): ${error.message}`);
    }
  }
  function send(call) {
    if (waiting.size >= MAX_WAITING) { failed(new KnovasError("too many reports are waiting", "backlog")); return; }
    const job = report(call).catch(failed).finally(() => waiting.delete(job));
    waiting.add(job);
  }

  return {
    name,
    signature,
    /** Run `work(payload)` and report the call. Gives back what `work` gives back, and throws what it throws. */
    async run(payload, work) {
      if (typeof work !== "function") throw new TypeError("run(payload, work): work is the function that does the job");
      const bytes = sizeOf(payload);
      const started = performance.now();
      let ok = false;
      try {
        const result = await work(payload);
        ok = true;
        return result;
      } finally {
        send({ source: from ?? null, target: to ?? null, bytes, duration_ms: Math.round(performance.now() - started), ok });
      }
    },
    /** Wait until every report so far is sent or has failed; call it before process.exit(). */
    async flush() {
      await Promise.all([...waiting]);
    },
  };
}
