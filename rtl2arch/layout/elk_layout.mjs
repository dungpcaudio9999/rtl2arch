import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
let ELK;
try {
  ELK = require("elkjs/lib/elk.bundled.js");
} catch {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const repoElk = path.resolve(here, "../../node_modules/elkjs/lib/elk.bundled.js");
  ELK = require(repoElk);
}

const elk = new ELK();

const chunks = [];
for await (const chunk of process.stdin) {
  chunks.push(chunk);
}
const inputText = Buffer.concat(chunks).toString("utf-8");
const graph = JSON.parse(inputText);

const laidOut = await elk.layout(graph);
process.stdout.write(JSON.stringify(laidOut));
