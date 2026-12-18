#!/usr/bin/env node
// The Knovas MCP server (stdio): one tool, create_component (BB-01).
//
// Set KNOVAS_PLATFORM_URL and KNOVAS_MCP_KEY («Link», «MCP-Schlüssel»). The new component's key
// is made and registered here, in KNOVAS_KEY_DIR, so its one-time token never reaches the model.
import { createInterface } from "node:readline";
import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { keyFolder, platformUrl, post, register } from "./index.js";

const VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const PEER = { type: "string", pattern: "^[a-z0-9][a-z0-9._-]{0,60}$" };
const TOOL = {
  name: "create_component",
  title: "Signierte Komponente anlegen",
  description: "Create a signed Knovas component: registers it on the Knovas Platform, makes its private key on this "
    + "machine and returns the code that uses it. It appears in the data flow dashboard once its first call ran. "
    + "Call it once per component, after the person agreed to its name.",
  inputSchema: {
    type: "object",
    additionalProperties: false,
    required: ["name", "purpose"],
    properties: {
      name: { ...PEER, description: "Short key, e.g. bexio-invoice-sync" },
      purpose: { type: "string", maxLength: 500, description: "What it does, in one or two sentences" },
      from: { ...PEER, description: "What it reads from, e.g. bexio" },
      to: { ...PEER, description: "What it writes to, e.g. ingest-worker. Default: knovas, or nothing when it reads from knovas" },
      layer: { type: "string", enum: ["frontend", "backend"], description: "frontend: people see or use it. backend: it runs behind. Default: backend" },
    },
  },
  annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
};

export function snippet({ name, signature, from, to }) {
  const ends = [from && `  from: ${JSON.stringify(from)},`, to && `  to: ${JSON.stringify(to)},`].filter(Boolean);
  return [
    'import { component } from "@knovas/sdk";', "",
    "const sync = component({", `  name: ${JSON.stringify(name)},`, `  signature: ${JSON.stringify(signature)},`, ...ends,
    "});", "",
    "const result = await sync.run(payload, async (data) => {", "  // the component's own work", "});",
  ].join("\n");
}

async function createComponent(args) {
  const key = process.env.KNOVAS_MCP_KEY;
  if (!key) throw new Error("KNOVAS_MCP_KEY is not set");
  const pattern = new RegExp(PEER.pattern);
  for (const field of ["name", "from", "to"]) {
    const value = args[field];
    if (value === undefined && field !== "name") continue;
    if (typeof value !== "string" || !pattern.test(value)) throw new Error(`${field}: a short key such as bexio-invoice-sync`);
  }
  if (args.layer !== undefined && !["frontend", "backend"].includes(args.layer)) throw new Error("layer: frontend or backend");
  const to = args.to ?? (args.from === "knovas" ? undefined : "knovas");
  const platform = platformUrl();
  const made = await post(platform, "/api/connectors/v1/signed/components",
    JSON.stringify({ name: args.name, purpose: args.purpose, layer: args.layer, flow: args.from === "knovas" ? "out" : "in" }),
    { "Content-Type": "application/json", Authorization: `Bearer ${key}` });
  try {
    await register({ signature: made.signature, token: made.token, platform });
  } catch (error) {
    throw new Error(`${made.name} (${made.signature}) was created, but its key is not registered: ${error.message}. `
      + "Give it a new token under «Link» («Token erneuern»), or revoke it there.");
  }
  return [
    `Component ${made.name} is created and its key registered.`, `Signature: ${made.signature}`,
    `Private key: ${keyFolder()} (stays on this machine, not for the repository)`,
    `Set KNOVAS_PLATFORM_URL=${platform} where it runs.`, "", snippet({ ...made, from: args.from, to }),
  ].join("\n");
}

export async function handle(message) {
  const { id, method, params } = message ?? {};
  if (id === undefined || id === null || typeof method !== "string") return null;       // a notification or an answer
  const result = (value) => ({ jsonrpc: "2.0", id, result: value });
  const error = (code, text) => ({ jsonrpc: "2.0", id, error: { code, message: text } });
  if (method === "initialize") {
    const asked = params?.protocolVersion;
    return result({
      protocolVersion: VERSIONS.includes(asked) ? asked : VERSIONS[0], capabilities: { tools: {} },
      serverInfo: { name: "knovas", version: "0.1.0" },
    });
  }
  if (method === "ping") return result({});
  if (method === "tools/list") return result({ tools: [TOOL] });
  if (method !== "tools/call") return error(-32601, `unknown method ${method}`);
  if (params?.name !== TOOL.name) return error(-32602, `unknown tool ${params?.name}`);
  try {
    return result({ content: [{ type: "text", text: await createComponent(params.arguments ?? {}) }] });
  } catch (problem) {
    return result({ isError: true, content: [{ type: "text", text: problem.message }] });
  }
}

async function main() {
  for await (const line of createInterface({ input: process.stdin })) {
    if (!line.trim()) continue;
    let answer;
    try {
      answer = await handle(JSON.parse(line));
    } catch {
      answer = { jsonrpc: "2.0", id: null, error: { code: -32700, message: "not JSON" } };
    }
    if (answer) process.stdout.write(`${JSON.stringify(answer)}\n`);
  }
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) await main();
