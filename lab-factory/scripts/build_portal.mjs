// Build the researcher workspace into public/research. Arguments (such as
// --check) pass through to build_research.mjs.
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const lab = fileURLToPath(new URL("../", import.meta.url));
execFileSync(process.execPath, [path.join(lab, "scripts/build_research.mjs"), ...process.argv.slice(2)], {stdio: "inherit"});
