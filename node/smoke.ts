/** Smoke real por stdio: levanta el server compilado y lista sus tools. */
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { fileURLToPath } from "node:url";
import { resolve, dirname } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));

// Permite apuntar a otro server.js (p.ej. el del bundle) vía argv[2].
const serverPath = process.argv[2]
  ? resolve(process.argv[2])
  : resolve(here, "dist", "server.js");
console.error("server:", serverPath);

const transport = new StdioClientTransport({
  command: process.execPath, // node
  args: [serverPath],
  env: { ...process.env, NODE_OPTIONS: "--no-warnings" },
});

const client = new Client({ name: "smoke", version: "1.0.0" });
await client.connect(transport);
const { tools } = await client.listTools();
const names = tools.map((t) => t.name).sort();
console.error("TOOLS:", names);
const expected = [
  "dejar_de_seguir",
  "listar_mis_expedientes",
  "login",
  "revisar_movimientos",
  "seguir_expediente",
  "ver_expediente",
];
const missing = expected.filter((e) => !names.includes(e));
console.error("missing:", missing);
await client.close();
if (missing.length > 0) {
  console.error("FALLA: faltan tools");
  process.exit(1);
}
console.error("OK: server stdio levanta y registra las 6 tools");
