// Writes THIRD_PARTY_NOTICES.txt next to the built portal (it ships in the `rigsby` package): the
// license of every npm package bundled into the portal, i.e. the production dependencies and theirs.
// Run by `npm run build`; client/hatch_build.py refuses to build the package without it.
import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const here = new URL("..", import.meta.url).pathname;
const out = join(here, "../rigsby_client/portal/static/THIRD_PARTY_NOTICES.txt");
const root = JSON.parse(readFileSync(join(here, "package.json"), "utf8"));

const seen = new Map();
const visit = (name) => {
  if (seen.has(name)) return;
  const dir = join(here, "node_modules", name);
  const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
  const file = readdirSync(dir).find((f) => /^(licen[cs]e|copying)(\.(md|txt))?$/i.test(f));
  if (!file) throw new Error(`${name} has no LICENSE file; add its notice by hand`);
  seen.set(name, { version: pkg.version, license: pkg.license, text: readFileSync(join(dir, file), "utf8").trim() });
  for (const dep of Object.keys(pkg.dependencies ?? {})) visit(dep);
};
for (const dep of Object.keys(root.dependencies ?? {})) visit(dep);

const parts = [...seen.entries()]
  .sort(([a], [b]) => a.localeCompare(b))
  .map(([name, p]) => `${name} ${p.version} (${p.license})\n${"-".repeat(60)}\n${p.text}\n`);
writeFileSync(
  out,
  "Rigsby's portal bundles the following open-source packages. Their licenses and notices:\n\n" +
    parts.join("\n"),
);
if (!existsSync(out)) throw new Error("notices not written");
console.log(`THIRD_PARTY_NOTICES.txt: ${[...seen.keys()].join(", ")}`);
