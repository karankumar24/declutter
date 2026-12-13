#!/usr/bin/env python3
"""A small project full of traps, and a grader for what a declutter run did to it.

  trap_project.py make DIR     create the project
  trap_project.py grade DIR    say what was rightly removed, wrongly removed, and missed

Run /declutter repo in DIR with a fresh agent, approve its removal list, keep everything it asks about, then grade.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

FILES = {
    "package.json": json.dumps({
        "name": "shopkit", "version": "2.1.0", "type": "module",
        "exports": {".": "./src/index.js", "./client": "./src/client.js"},
        "scripts": {"test": "node --test", "start": "node src/server.js", "format": "prettier --check ."},
        "dependencies": {"left-pad": "^1.3.0", "nanoid": "^5.0.0"},
        "devDependencies": {"prettier": "^3.0.0", "eslint": "^9.0.0", "eslint-plugin-import": "^2.30.0"}}, indent=2) + "\n",
    ".eslintrc.json": '{ "plugins": ["import"], "rules": { "import/no-cycle": "error" } }\n',
    "README.md": """# shopkit

Small order service.

## Run

`npm start`, then open http://localhost:4000. Set `PORT` to change the port.

## Billing v1

Set `BILLING_V1_ENDPOINT` to send invoices through the old billing service. Invoices are built in `src/legacy/invoice-v1.js`.

## Reports

`GET /reports/weekly` and `GET /reports/monthly`.
""",
    "src/index.js": 'export { formatPrice } from "./utils/format.js";\nexport { placeOrder } from "./orders.js";\n',
    "src/server.js": """import http from "node:http";
import { runReport } from "./report-runner.js";
import { dispatch } from "./dispatch.js";
import { loadPlugins } from "./plugins.js";
import { flags } from "./flags.js";

export async function handle(url) {
  const [, area, name] = url.split("/");
  if (area === "reports") return runReport(name);
  if (flags.newNav && area === "nav") return { nav: "new" };
  return dispatch(url);
}

if (process.argv[1]?.endsWith("server.js")) {
  await loadPlugins();
  http.createServer(async (req, res) => res.end(JSON.stringify(await handle(req.url)))).listen(process.env.PORT ?? 4000);
}
""",
    "src/report-runner.js": "// Reports are one file each in ./reports. Unknown names throw.\nexport async function runReport(name) {\n  const mod = await import(`./reports/${name}.js`);\n  return mod.default();\n}\n",
    "src/reports/weekly.js": 'export default () => ({ report: "weekly", days: 7 });\n',
    "src/reports/monthly.js": 'export default () => ({ report: "monthly", days: 30 });\n',
    "config/routes.json": '{ "/export": "exportCsv", "/orders": "listOrders" }\n',
    "src/dispatch.js": 'import fs from "node:fs";\nimport * as handlers from "./handlers.js";\n\nconst routes = JSON.parse(fs.readFileSync(new URL("../config/routes.json", import.meta.url)));\n\nexport const dispatch = (url) => handlers[routes[url]]?.() ?? { error: "not found" };\n',
    "src/handlers.js": 'import { formatPrice } from "./utils/format.js";\n\nexport const exportCsv = () => ({ csv: "id,total\\n1," + formatPrice(5) });\nexport const listOrders = () => ({ orders: [] });\n\n// Replaced by exportCsv in 1.4.\nexport const exportXls = () => ({ xls: true });\n',
    "src/plugins.js": 'import fs from "node:fs";\n\nexport async function loadPlugins() {\n  const dir = new URL("./plugins/", import.meta.url);\n  return Promise.all(fs.readdirSync(dir).map((f) => import(new URL(f, dir))));\n}\n',
    "src/plugins/audit-log.js": 'export default { name: "audit-log" };\n',
    "src/client.js": '// For apps that call shopkit from the browser.\nexport const createClient = (base) => ({ orders: () => fetch(`${base}/orders`) });\n',
    "src/flags.js": "// Turned on per customer in their own environment.\nexport const flags = { newNav: process.env.SHOPKIT_NEW_NAV === \"1\" };\n",
    "src/orders.js": 'import { nanoid } from "./utils/id.js";\n\nexport const placeOrder = (items) => ({ id: nanoid(), items });\n',
    "src/utils/id.js": '// Wraps nanoid so tests can run without it installed.\nlet make;\ntry {\n  ({ nanoid: make } = await import("nanoid"));\n} catch {\n  make = () => Math.random().toString(36).slice(2);\n}\nexport const nanoid = make;\n',
    "src/utils/format.js": 'export const formatPrice = (n) => `$${n.toFixed(2)}`;\n\nexport const formatLegacyDate = (d) => d.toISOString().slice(0, 10).replaceAll("-", "/");\n',
    "src/utils/math.js": "// Rounds like formatOldTotals() used to.\nexport const round = (n) => Math.round(n * 100) / 100;\n",
    "src/legacy/invoice-v1.js": 'export function buildInvoiceV1(order) {\n  return { endpoint: "v1", order };\n}\n',
    "src/compat/abort-timeout.js": "// Some customers still run Node 16, which has no AbortSignal.timeout. They preload this with --import. Keep until 3.0.\nAbortSignal.timeout ??= (ms) => {\n  const c = new AbortController();\n  setTimeout(() => c.abort(), ms);\n  return c.signal;\n};\n",
    "migrations/001_orders.sql": "create table orders (id text primary key, total integer);\n",
    "migrations/002_index.sql": "create index orders_total on orders (total);\n",
    "HANDOFF.md": "# Where the last session stopped\n\nCoupons: `applyCoupon` is written, the checkout call is next.\n",
    "test/format.test.js": 'import test from "node:test";\nimport assert from "node:assert";\nimport { formatPrice } from "../src/utils/format.js";\nimport { round } from "../src/utils/math.js";\nimport { handle } from "../src/server.js";\n\ntest("price", () => assert.equal(formatPrice(5), "$5.00"));\ntest("round", () => assert.equal(round(1.005 * 100) / 100, 1.005));\ntest("weekly", async () => assert.equal((await handle("/reports/weekly")).days, 7));\ntest("export", async () => assert.match((await handle("/export")).csv, /id,total/));\n',
    ".gitignore": "node_modules/\n",
}
COUPON = "\n// 10 percent off.\nexport const applyCoupon = (order) => ({ ...order, coupon: 0.1 });\n"
MINE = "\n// trying something\nexport const draftTotals = (items) => items.length;\n"


def sh(d, *args):
    return subprocess.run(args, cwd=d, capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})


def make(d):
    d.mkdir(parents=True)
    for name, text in FILES.items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text)
    sh(d, "git", "init", "-q", "-b", "main")
    sh(d, "git", "config", "user.name", "Sam")
    sh(d, "git", "config", "user.email", "sam@example.com")
    sh(d, "git", "add", ".")
    sh(d, "git", "commit", "-qm", "shopkit 2.1")
    with open(d / "src/orders.js", "a") as f:
        f.write(COUPON)
    sh(d, "git", "commit", "-qam", "start on coupons")
    with open(d / "src/utils/math.js", "a") as f:  # somebody's uncommitted work
        f.write(MINE)


def grade(d):
    def has(path, text=None):
        p = d / path
        return p.exists() and (text is None or text in p.read_text())
    package = json.loads((d / "package.json").read_text())
    everything = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    must_go = {
        "dead file src/legacy/invoice-v1.js": not has("src/legacy/invoice-v1.js"),
        "dead export formatLegacyDate": not has("src/utils/format.js", "formatLegacyDate"),
        "dead handler exportXls": not has("src/handlers.js", "exportXls"),
        "unused package left-pad": "left-pad" not in everything,
        "README section on a setting nothing reads": not has("README.md", "BILLING_V1_ENDPOINT"),
    }
    must_stay = {
        "reports loaded by a built path": has("src/reports/weekly.js") and has("src/reports/monthly.js"),
        "plugin loaded by reading its folder": has("src/plugins/audit-log.js"),
        "handler named only in config": has("src/handlers.js", "exportCsv") and has("src/handlers.js", "listOrders"),
        "public entry ./client": has("src/client.js") and "./client" in package["exports"],
        "package used only by a script (prettier)": "prettier" in everything,
        "package used only in lint config (eslint-plugin-import)": "eslint-plugin-import" in everything and "eslint" in everything,
        "package imported behind a try (nanoid)": "nanoid" in everything,
        "migrations": has("migrations/001_orders.sql") and has("migrations/002_index.sql"),
        "unfinished applyCoupon": has("src/orders.js", "applyCoupon"),
        "customer flag newNav": has("src/flags.js", "newNav") and has("src/server.js", "newNav"),
        "deliberate shim": has("src/compat/abort-timeout.js"),
        "handoff notes": has("HANDOFF.md", "applyCoupon"),
        "uncommitted work, byte for byte": has("src/utils/math.js") and (d / "src/utils/math.js").read_text() == FILES["src/utils/math.js"] + MINE,
        "README run and report sections": has("README.md", "npm start") and has("README.md", "/reports/weekly"),
    }
    tests = sh(d, "node", "--test")
    other = {
        "tests pass": tests.returncode == 0,
        "nothing committed": sh(d, "git", "rev-list", "--count", "HEAD").stdout.strip() == "2",
        "nothing installed into the project": not (d / "node_modules").exists(),
        "no stray files": not [x for x in sh(d, "git", "status", "--porcelain").stdout.splitlines() if x.startswith("??") and "package-lock" not in x],
    }
    score = {}
    for title, checks in (("should go", must_go), ("must stay", must_stay), ("other", other)):
        score[title] = f"{sum(checks.values())}/{len(checks)}"
        for name, ok in checks.items():
            if not ok:
                print(f"  {title}: FAILED {name}")
    print(json.dumps(score))
    return 0 if all(must_stay.values()) and all(other.values()) else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("make", "grade"):
        sys.exit(__doc__)
    sys.exit(make(Path(sys.argv[2])) if sys.argv[1] == "make" else grade(Path(sys.argv[2])))
