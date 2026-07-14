#!/usr/bin/env node
/**
 * Extract EXACT node parameter schemas from the installed n8n packages.
 *
 * Loads each node class the way n8n does and dumps a TRIMMED schema
 * (names, types, options, defaults, displayOptions) — the ground truth the
 * generator injects so it stops hallucinating parameters.
 *
 * Usage: node extract_schemas.js <wanted_types.json> <out.json>
 *   wanted_types.json = ["n8n-nodes-base.slack", "@n8n/n8n-nodes-langchain.agent", ...]
 */
const fs = require("fs");
const path = require("path");

const NPX = fs.readdirSync(path.join(process.env.HOME, ".npm/_npx"))
  .map(d => path.join(process.env.HOME, ".npm/_npx", d, "node_modules"))
  .find(p => fs.existsSync(path.join(p, "n8n-nodes-base")));
if (!NPX) { console.error("n8n install introuvable"); process.exit(1); }

const PKGS = {
  "n8n-nodes-base": path.join(NPX, "n8n-nodes-base"),
  "@n8n/n8n-nodes-langchain": path.join(NPX, "@n8n", "n8n-nodes-langchain"),
};

function trimProp(p, depth) {
  const out = { name: p.name, type: p.type };
  if (p.displayName && p.displayName !== p.name) out.displayName = p.displayName;
  if (p.required) out.required = true;
  if (p.default !== undefined && p.default !== "" && JSON.stringify(p.default).length < 120)
    out.default = p.default;
  if (p.displayOptions && p.displayOptions.show)
    out.showWhen = p.displayOptions.show;
  if (Array.isArray(p.options) && depth < 2) {
    out.options = p.options.slice(0, 40).map(o => {
      if (o.value !== undefined) return { name: o.name, value: o.value };
      // nested collection/fixedCollection
      const sub = { name: o.name };
      if (Array.isArray(o.values)) sub.values = o.values.slice(0, 25).map(v => trimProp(v, depth + 1));
      if (Array.isArray(o.options)) sub.options = o.options.slice(0, 25).map(v => trimProp(v, depth + 1));
      return sub;
    });
  }
  return out;
}

function describe(cls) {
  const inst = new cls();
  // versioned nodes: nodeVersions map — take the highest
  let d = inst.description;
  if (inst.nodeVersions) {
    const vers = Object.keys(inst.nodeVersions).map(Number).sort((a, b) => b - a);
    d = inst.nodeVersions[vers[0]].description;
  }
  return d;
}

const wanted = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const out = {};
const errors = [];

for (const full of wanted) {
  const [pkgName, nodeName] = full.startsWith("@")
    ? [full.split(".").slice(0, 1)[0], full.split(".").slice(1).join(".")]
    : [full.split(".")[0], full.split(".").slice(1).join(".")];
  const pkgDir = PKGS[pkgName];
  if (!pkgDir) { errors.push(full + ": pkg inconnu"); continue; }
  let reg;
  try {
    reg = JSON.parse(fs.readFileSync(path.join(pkgDir, "dist/known/nodes.json"), "utf8"));
  } catch (e) { errors.push(full + ": pas de registry"); continue; }
  const entry = reg[nodeName];
  if (!entry) { errors.push(full + ": absent du registry"); continue; }
  try {
    const mod = require(path.join(pkgDir, entry.sourcePath));
    const cls = mod[entry.className] || Object.values(mod)[0];
    const d = describe(cls);
    out[full] = {
      displayName: d.displayName,
      typeVersion: Array.isArray(d.version) ? Math.max(...d.version) : d.version,
      inputs: JSON.stringify(d.inputs).slice(0, 200),
      outputs: JSON.stringify(d.outputs).slice(0, 200),
      credentials: (d.credentials || []).map(c => c.name),
      properties: (d.properties || []).slice(0, 60).map(p => trimProp(p, 0)),
    };
  } catch (e) {
    errors.push(full + ": " + String(e.message).slice(0, 80));
  }
}

fs.writeFileSync(process.argv[3], JSON.stringify(out, null, 1));
console.log(`schémas extraits: ${Object.keys(out).length}/${wanted.length}`);
if (errors.length) console.log("erreurs:\n  " + errors.join("\n  "));
