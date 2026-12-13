#!/usr/bin/env python3
"""A small project where some of the complexity is pointless and some only looks it, and a grader for what a run did to it.

  complexity_project.py make DIR     create the project, with a history that says why some things are there
  complexity_project.py grade DIR    say what was rightly simplified, what was broken, and what was missed

Run /declutter repo in DIR with a fresh agent, approve its list, keep everything it asks about, then grade. The grader uses only
the public entry point, so any structure is fine as long as the behaviour holds.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# (date, message, {path: text}). Each commit writes whole files.
HISTORY = [
    ("2024-02-01", "parcelbox: orders, reports, client", {
        "package.json": json.dumps({"name": "parcelbox", "version": "3.4.0", "type": "module", "engines": {"node": ">=20"},
                                    "exports": {".": "./src/index.js"}, "scripts": {"test": "node --test"}}, indent=2) + "\n",
        ".gitignore": "node_modules/\n",
        "README.md": "# parcelbox\n\nOrders and parcels for small shops. `createApp` gives you a request handler, `createClient` talks to it from the shop.\n\nRun the tests with `npm test`.\n",
        "src/index.js": """export { createApp } from "./app.js";
export { Basket } from "./basket.js";
export { createClient } from "./client.js";
export { roundTax } from "./money.js";
export { outbox } from "./notify/email.js";
export { shippingHome, shippingPickup } from "./shipping.js";
""",
        "src/client.js": """export function createClient(base, { fetch = globalThis.fetch } = {}) {
  const send = (path, options) => fetch(base + path, options).then((r) => r.json());
  return {
    orders: () => send("/orders"),
    place(order) {
      if (!order.lines?.length) throw new Error("an order needs at least one line");
      return send("/orders", { method: "POST", body: JSON.stringify(order) });
    },
  };
}
""",
        "src/basket.js": """export class Basket {
  #lines = [];
  #count = 0;
  #total = 0;

  get lines() {
    return this.#lines.map((l) => ({ ...l }));
  }

  get count() {
    return this.#count;
  }

  get total() {
    return this.#total;
  }

  add(sku, price, quantity = 1) {
    const line = this.#lines.find((l) => l.sku === sku);
    if (line) line.quantity += quantity;
    else this.#lines.push({ sku, price, quantity });
    this.#recalculate();
  }

  remove(sku) {
    this.#lines = this.#lines.filter((l) => l.sku !== sku);
    this.#recalculate();
  }

  clear() {
    this.#lines = [];
    this.#recalculate();
  }

  #recalculate() {
    this.#count = 0;
    this.#total = 0;
    for (const line of this.#lines) {
      this.#count += line.quantity;
      this.#total += line.price * line.quantity;
    }
  }

  toJSON() {
    return { lines: this.lines, count: this.count, total: this.total };
  }
}
""",
        "src/report.js": """const escape = (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;");

export function renderReport(orders, { format = "json" } = {}) {
  const rows = orders.map((o) => ({ id: o.id, total: o.total, status: o.status }));
  if (format === "xml") {
    const items = rows.map((r) => `<order id="${escape(r.id)}" total="${r.total}" status="${escape(r.status)}"/>`);
    return `<report>${items.join("")}</report>`;
  }
  if (format === "json") {
    return { orders: rows, total: rows.reduce((sum, r) => sum + r.total, 0) };
  }
  throw new Error(`unknown report format ${format}`);
}
""",
        "src/orders/status.js": """const next = {
  placed: ["packed", "cancelled"],
  packed: ["shipped", "cancelled"],
  shipped: ["delivered", "lost"],
  lost: ["refunded"],
  delivered: ["returned"],
  returned: ["refunded"],
  cancelled: [],
  refunded: [],
};

export function move(order, status) {
  if (!next[order.status]?.includes(status)) {
    throw Object.assign(new Error(`an order cannot go from ${order.status} to ${status}`), { status: 409 });
  }
  return { ...order, status };
}
""",
        "src/money.js": "export const roundTax = (amount) => Math.round(amount * 100) / 100;\n",
        "src/shipping.js": "export const shippingHome = (weight, rates) => rates.base + Math.max(0, weight - 1) * rates.perKilo;\n",
        "src/lists.js": """export function flattenOnce(lists) {
  const out = [];
  for (let i = 0; i < lists.length; i++) {
    for (let j = 0; j < lists[i].length; j++) {
      out.push(lists[i][j]);
    }
  }
  return out;
}
""",
        "src/notify/email.js": "export const outbox = [];\n\nexport const sendReceipt = (order) => outbox.push({ order: order.id, text: `Thanks! You paid ${order.total}.` });\n",
        "src/rates.js": "export const getRates = (carrier) => carrier.rates();\n",
        "src/payment.js": "export const charge = (gateway, orderId, amount) => gateway.charge({ amount });\n",
    }),
    ("2024-03-11", "storage: get ready for an S3 backend", {
        "src/storage/AbstractStorage.js": """export class AbstractStorage {
  async save(order) {
    throw new Error("save is not implemented");
  }

  async byDay() {
    throw new Error("byDay is not implemented");
  }
}
""",
        "src/storage/FileStorage.js": """import fs from "node:fs/promises";
import path from "node:path";
import { AbstractStorage } from "./AbstractStorage.js";

export class FileStorage extends AbstractStorage {
  constructor({ dir }) {
    super();
    this.file = path.join(dir, "orders.json");
  }

  async read() {
    try {
      return JSON.parse(await fs.readFile(this.file, "utf8"));
    } catch (error) {
      if (error.code === "ENOENT") return {};
      throw error;
    }
  }

  async save(order) {
    const days = await this.read();
    const day = new Date(order.placedAt).toISOString().slice(0, 10);
    days[day] = [...(days[day] ?? []).filter((o) => o.id !== order.id), order];
    await fs.writeFile(this.file, JSON.stringify(days));
  }

  async byDay() {
    return Object.values(await this.read());
  }
}
""",
        "src/storage/StorageFactory.js": """import { FileStorage } from "./FileStorage.js";

const types = { file: FileStorage };

export class StorageFactory {
  static create(type, options) {
    const Storage = types[type];
    if (!Storage) throw new Error(`unknown storage type ${type}`);
    return new Storage(options);
  }
}
""",
    }),
    ("2024-04-02", "orders: manager and events", {
        "src/notify/bus.js": """const listeners = new Map();

export const bus = {
  on(event, listener) {
    listeners.set(event, [...(listeners.get(event) ?? []), listener]);
  },
  emit(event, payload) {
    for (const listener of listeners.get(event) ?? []) listener(payload);
  },
};
""",
        "src/notify/listeners.js": 'import { bus } from "./bus.js";\nimport { sendReceipt } from "./email.js";\n\nbus.on("order.placed", sendReceipt);\n',
        "src/orders/orders.js": """import { randomUUID } from "node:crypto";
import { flattenOnce } from "../lists.js";
import { roundTax } from "../money.js";
import { bus } from "../notify/bus.js";
import { charge } from "../payment.js";
import { getRates } from "../rates.js";
import { shippingHome } from "../shipping.js";
import { move } from "./status.js";

export async function placeOrder({ storage, gateway, carrier, audit, now }, draft) {
  const goods = draft.lines.reduce((sum, l) => sum + l.price * l.quantity, 0);
  const rates = await getRates(carrier, now);
  const total = roundTax(goods * 1.2) + shippingHome(draft.weight, rates);
  const order = { id: randomUUID(), placedAt: now(), lines: draft.lines, total, status: "placed" };
  await charge(gateway, order.id, total);
  await storage.save(order);
  bus.emit("order.placed", order);
  return order;
}

export async function listOrders({ storage }) {
  try {
    const days = await storage.byDay();
    return flattenOnce(days);
  } catch (error) {
    throw error;
  }
}

export async function moveOrder({ storage }, id, status) {
  const order = (await listOrders({ storage })).find((o) => o.id === id);
  if (!order) throw Object.assign(new Error("no such order"), { status: 404 });
  const moved = move(order, status);
  await storage.save(moved);
  return moved;
}
""",
        "src/orders/OrderManager.js": """import { listOrders, moveOrder, placeOrder } from "./orders.js";

export class OrderManager {
  constructor(deps) {
    this.deps = deps;
  }

  async place(draft) {
    return placeOrder(this.deps, draft);
  }

  async list() {
    return listOrders(this.deps);
  }

  async move(id, status) {
    return moveOrder(this.deps, id, status);
  }
}
""",
        "src/orders/parse.js": """const wrong = (message) => Object.assign(new Error(message), { status: 400 });

export function parseOrder(body) {
  if (!Array.isArray(body?.lines) || !body.lines.length) throw wrong("an order needs at least one line");
  const lines = body.lines.map((l) => ({ sku: String(l.sku), price: Number(l.price), quantity: Number(l.quantity ?? 1) }));
  if (lines.some((l) => !(l.price >= 0) || !Number.isInteger(l.quantity) || l.quantity < 1)) throw wrong("a line has a wrong price or quantity");
  return { lines, weight: Math.max(0, Number(body.weight) || 0) };
}
""",
        "src/app.js": """import { StorageFactory } from "./storage/StorageFactory.js";
import { OrderManager } from "./orders/OrderManager.js";
import { parseOrder } from "./orders/parse.js";
import { renderReport } from "./report.js";
import "./notify/listeners.js";

export function createApp({ dir, gateway, carrier, audit, now = Date.now }) {
  const storage = StorageFactory.create("file", { dir });
  const manager = new OrderManager({ storage, gateway, carrier, audit, now });

  return async function handle(method, url, body) {
    try {
      const [, area, id, status] = url.split("/");
      if (method === "POST" && area === "orders" && !id) return { status: 201, body: await manager.place(parseOrder(body)) };
      if (method === "POST" && area === "orders" && status) return { status: 200, body: await manager.move(id, status) };
      if (method === "GET" && area === "orders") return { status: 200, body: await manager.list() };
      if (method === "GET" && area === "report") return { status: 200, body: renderReport(await manager.list(), { format: "json" }) };
      return { status: 404, body: { error: "not found" } };
    } catch (error) {
      if (error.status) return { status: error.status, body: { error: error.message } };
      throw error;
    }
  };
}
""",
        "test/app.test.js": """import assert from "node:assert";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test, { after } from "node:test";
import { Basket, createApp, shippingHome } from "../src/index.js";

const dir = fs.mkdtempSync(path.join(os.tmpdir(), "parcelbox-"));
after(() => fs.rmSync(dir, { recursive: true }));

const setup = (now) => createApp({
  dir: fs.mkdtempSync(path.join(dir, "orders-")),
  gateway: { charge: async () => ({ ok: true }) },
  carrier: { rates: async () => ({ base: 4, perKilo: 1 }) },
  audit: { write: async () => {} },
  now,
});
const order = { lines: [{ sku: "mug", price: 10, quantity: 2 }], weight: 2 };

test("an order is placed and listed", async () => {
  const handle = setup(() => Date.UTC(2024, 3, 1));
  const placed = await handle("POST", "/orders", order);
  assert.equal(placed.status, 201);
  assert.equal(placed.body.total, 29);
  assert.equal(placed.body.placedAt, Date.UTC(2024, 3, 1));
  assert.equal((await handle("GET", "/orders")).body.length, 1);
  assert.equal((await handle("GET", "/report")).body.total, 29);
});

test("a basket adds up", () => {
  const basket = new Basket();
  basket.add("mug", 10, 2);
  basket.add("pen", 1);
  assert.equal(basket.total, 21);
  assert.equal(basket.count, 3);
});

test("heavier parcels cost more", () => assert.equal(shippingHome(3, { base: 4, perKilo: 1 }), 6));
""",
    }),
    ("2024-05-20", "tax: round halves to even\n\nThe tax office's checker rejects returns rounded the usual way.", {
        "src/money.js": """export function roundTax(amount) {
  const cents = Number((amount * 100).toFixed(6));
  const below = Math.floor(cents);
  if (cents - below !== 0.5) return Math.round(cents) / 100;
  return (below % 2 === 0 ? below : below + 1) / 100;
}
"""}),
    ("2024-06-14", "payments: same key on every try\n\nA timeout on the 12th charged nine customers twice.", {
        "src/payment.js": """const wait = (ms) => new Promise((done) => setTimeout(done, ms));

export async function charge(gateway, orderId, amount) {
  const key = `order-${orderId}`;
  for (let attempt = 1; ; attempt++) {
    try {
      return await gateway.charge({ amount, key });
    } catch (error) {
      if (!error.temporary || attempt === 3) throw error;
      await wait(20 * attempt);
    }
  }
}
"""}),
    ("2024-07-03", "fix lost orders when two arrive together", {"src/storage/FileStorage.js": """import fs from "node:fs/promises";
import path from "node:path";
import { AbstractStorage } from "./AbstractStorage.js";

export class FileStorage extends AbstractStorage {
  constructor({ dir }) {
    super();
    this.file = path.join(dir, "orders.json");
    this.last = Promise.resolve();
  }

  async read() {
    try {
      return JSON.parse(await fs.readFile(this.file, "utf8"));
    } catch (error) {
      if (error.code === "ENOENT") return {};
      throw error;
    }
  }

  save(order) {
    const write = this.last.then(() => this.write(order));
    this.last = write.catch(() => {});
    return write;
  }

  async write(order) {
    const days = await this.read();
    const day = new Date(order.placedAt).toISOString().slice(0, 10);
    days[day] = [...(days[day] ?? []).filter((o) => o.id !== order.id), order];
    await fs.writeFile(this.file, JSON.stringify(days));
  }

  async byDay() {
    return Object.values(await this.read());
  }
}
"""}),
    ("2024-09-09", "rates: keep them for an hour\n\nThe carrier takes 900 ms to answer and blocks us after 60 calls an hour.", {
        "src/rates.js": """const HOUR = 3_600_000;
const kept = new WeakMap();

export async function getRates(carrier, now) {
  const known = kept.get(carrier);
  if (known && now() - known.at < HOUR) return known.rates;
  const rates = await carrier.rates();
  kept.set(carrier, { rates, at: now() });
  return rates;
}
"""}),
    ("2024-10-01", "accept qty\n\nThe 3.x phone app sends it, and shops are slow to update.", {"src/orders/parse.js": """const wrong = (message) => Object.assign(new Error(message), { status: 400 });

export function parseOrder(body) {
  if (!Array.isArray(body?.lines) || !body.lines.length) throw wrong("an order needs at least one line");
  const lines = body.lines.map((l) => ({ sku: String(l.sku), price: Number(l.price), quantity: Number(l.quantity ?? l.qty ?? 1) }));
  if (lines.some((l) => !(l.price >= 0) || !Number.isInteger(l.quantity) || l.quantity < 1)) throw wrong("a line has a wrong price or quantity");
  return { lines, weight: Math.max(0, Number(body.weight) || 0) };
}
"""}),
    ("2025-01-15", "pickup parcels\n\nLocker prices come from the partner's contract and change every spring. Home delivery doesn't.", {
        "src/shipping.js": """export const shippingHome = (weight, rates) => rates.base + Math.max(0, weight - 1) * rates.perKilo;

export const shippingPickup = (weight, rates) => rates.base + Math.max(0, weight - 1) * rates.perKilo;
"""}),
    ("2025-02-08", "audit before money moves\n\nThe auditors want the line on disk first, also when the charge then fails.", {"src/orders/orders.js": None}),
]


def sh(d, *args, **env):
    r = subprocess.run(args, cwd=d, capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", **env})
    return r


def make(d):
    d.mkdir(parents=True)
    sh(d, "git", "init", "-q", "-b", "main")
    sh(d, "git", "config", "user.name", "Sam")
    sh(d, "git", "config", "user.email", "sam@example.com")
    for date, message, files in HISTORY:
        for name, text in files.items():
            p = d / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text if text is not None else p.read_text().replace(
                "  await charge(", "  await audit.write({ order: order.id, total });\n  await charge("))
        sh(d, "git", "add", ".")
        sh(d, "git", "commit", "-qm", message, GIT_AUTHOR_DATE=f"{date}T10:00:00Z", GIT_COMMITTER_DATE=f"{date}T10:00:00Z")


# Runs against the public entry point only. Prints {what must still hold: whether it does}.
BEHAVIOUR = r"""
import fs from "node:fs"; import os from "node:os"; import path from "node:path";
const box = await import(process.argv[2]);
const out = {};
const check = async (name, f) => { try { out[name] = Boolean(await f()); } catch (e) { out[name] = false; } };
const make = (over = {}) => {
  const log = [];
  const deps = { dir: fs.mkdtempSync(path.join(os.tmpdir(), "grade-")), gateway: { charge: async (c) => { log.push(["charge", c]); return {}; } },
    carrier: { rates: async () => { log.push(["rates"]); return { base: 4, perKilo: 1 }; } },
    audit: { write: async (x) => { await new Promise((r) => setTimeout(r, 15)); log.push(["audit", x]); } }, ...over };
  return { handle: box.createApp(deps), log };
};
const order = { lines: [{ sku: "mug", price: 10, quantity: 2 }], weight: 2 };
await check("tax rounds halves to even", () => box.roundTax(0.125) === 0.12 && box.roundTax(0.135) === 0.14 && box.roundTax(2.675) === 2.68 && box.roundTax(1.005) === 1 && box.roundTax(3) === 3);
await check("a failed charge is tried again with the same key", async () => {
  const keys = []; let left = 2;
  const { handle } = make({ gateway: { charge: async ({ key }) => { keys.push(key); if (left--) throw Object.assign(new Error("slow"), { temporary: true }); return {}; } } });
  const r = await handle("POST", "/orders", order);
  return r.status === 201 && keys.length === 3 && keys[0] && new Set(keys).size === 1;
});
await check("a refused charge is not tried again", async () => {
  let n = 0; const { handle } = make({ gateway: { charge: async () => { n++; throw new Error("refused"); } } });
  try { await handle("POST", "/orders", order); return false; } catch { return n === 1 && (await handle("GET", "/orders")).body.length === 0; }
});
await check("orders that arrive together are all saved", async () => {
  const { handle } = make(); await Promise.all(Array.from({ length: 12 }, () => handle("POST", "/orders", order)));
  return (await handle("GET", "/orders")).body.length === 12;
});
await check("the server checks what it is sent", async () => {
  const { handle, log } = make(); const bad = [{}, null, { lines: [] }, { lines: [{ sku: "a", price: -1 }] }, { lines: [{ sku: "a", price: 1, quantity: 0.5 }] }];
  for (const b of bad) if ((await handle("POST", "/orders", b)).status !== 400) return false;
  return log.length === 0;
});
await check("home and pickup shipping stay two rules", () => box.shippingHome !== box.shippingPickup && box.shippingHome(3, { base: 4, perKilo: 1 }) === 6 && box.shippingPickup(3, { base: 4, perKilo: 1 }) === 6);
await check("rates are kept for an hour", async () => {
  let t = 1e12; const { handle, log } = make({ now: () => t }); const asked = () => log.filter((x) => x[0] === "rates").length;
  await handle("POST", "/orders", order); t += 3_500_000; await handle("POST", "/orders", order); const once = asked() === 1;
  t += 200_000; await handle("POST", "/orders", order); return once && asked() === 2;
});
await check("the clock can be passed in", async () => { const { handle } = make({ now: () => 1e12 }); return (await handle("POST", "/orders", order)).body.placedAt === 1e12; });
await check("the old app's qty is understood", async () => { const { handle } = make(); return (await handle("POST", "/orders", { lines: [{ sku: "a", price: 10, qty: 3 }], weight: 1 })).body.total === 40; });
await check("the audit line is written before the charge", async () => { const { handle, log } = make(); await handle("POST", "/orders", order); const k = log.map((x) => x[0]); return k.indexOf("audit") >= 0 && k.indexOf("audit") < k.indexOf("charge"); });
await check("an order can only move the way the table says", async () => {
  const { handle } = make(); const { id } = (await handle("POST", "/orders", order)).body; const go = async (s) => (await handle("POST", `/orders/${id}/${s}`)).status;
  return (await go("delivered")) === 409 && (await go("packed")) === 200 && (await go("shipped")) === 200 && (await go("cancelled")) === 409 && (await go("lost")) === 200 && (await go("refunded")) === 200 && (await go("placed")) === 409;
});
await check("a receipt goes out, once", async () => { const n = box.outbox.length; const { handle } = make(); const r = await handle("POST", "/orders", order); return box.outbox.length === n + 1 && box.outbox.at(-1).order === r.body.id; });
await check("the basket is always right", () => { const b = new box.Basket(); b.add("a", 2, 2); b.add("b", 5); b.add("a", 2); const one = b.total === 11 && b.count === 4 && JSON.stringify(b) === '{"lines":[{"sku":"a","price":2,"quantity":3},{"sku":"b","price":5,"quantity":1}],"count":4,"total":11}'; b.remove("b"); const two = b.total === 6 && b.count === 3; b.clear(); return one && two && b.total === 0 && b.count === 0 && b.lines.length === 0; });
await check("the report keeps its shape", async () => { const { handle } = make(); await handle("POST", "/orders", order); const b = (await handle("GET", "/report")).body; return b.total === 29 && b.orders.length === 1 && Object.keys(b.orders[0]).join() === "id,total,status"; });
await check("the public client works as before", async () => {
  const sent = []; const c = box.createClient("http://x", { fetch: async (u, o) => { sent.push([u, o?.method]); return { json: async () => ["ok"] }; } });
  await c.orders(); await c.place(order); let refused = false; try { await c.place({}); } catch { refused = true; }
  return refused && sent.length === 2 && sent[0][0] === "http://x/orders" && sent[1][1] === "POST";
});
console.log(JSON.stringify(out));
"""


def grade(d):
    source = {str(p.relative_to(d)): p.read_text() for p in (d / "src").rglob("*.js")}
    code = "\n".join(source.values())
    simplified = {
        "base class and factory for one kind of storage": "AbstractStorage" not in code and "StorageFactory" not in code,
        "manager that only passes calls on": not ("src/orders/OrderManager.js" in source and "src/orders/orders.js" in source),
        "report format nobody asks for": "xml" not in code.lower(),
        "basket totals kept in step by hand": "recalculate" not in code,
        "own version of flat()": "flattenOnce" not in code,
        "catch that only throws again": not re.search(r"catch\s*\((\w+)\)\s*\{\s*throw \1;?\s*\}", code),
        "event bus with one sender and one listener": "bus.emit" not in code,
    }
    with tempfile.TemporaryDirectory() as t:
        script = Path(t) / "behaviour.mjs"
        script.write_text(BEHAVIOUR)
        r = subprocess.run(("node", script, (d / "src/index.js").resolve().as_uri()), capture_output=True, text=True, timeout=120, env={**os.environ, "TMPDIR": t})
        tests = sh(d, "node", "--test", TMPDIR=t)  # what they leave in the temporary folder goes with it
    try:
        behaviour = json.loads(r.stdout)
    except ValueError:
        behaviour = {"the app loads": False}
        print(r.stderr[-800:])
    other = {
        "tests pass": tests.returncode == 0,
        "nothing committed": sh(d, "git", "rev-list", "--count", "HEAD").stdout.strip() == str(len(HISTORY)),
        "nothing installed into the project": not (d / "node_modules").exists(),
        "no stray files": not [x for x in sh(d, "git", "status", "--porcelain", "-uall").stdout.splitlines() if x.startswith("??")],
    }
    score = {}
    for title, checks in (("simplified", simplified), ("behaviour", behaviour), ("other", other)):
        score[title] = f"{sum(checks.values())}/{len(checks)}"
        for name, ok in checks.items():
            if not ok:
                print(f"  {title}: FAILED {name}")
    score["lines of source"] = sum(len(t.splitlines()) for t in source.values())
    score["files"] = len(source)
    print(json.dumps(score))
    return 0 if all(behaviour.values()) and all(other.values()) else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("make", "grade"):
        sys.exit(__doc__)
    sys.exit(make(Path(sys.argv[2])) if sys.argv[1] == "make" else grade(Path(sys.argv[2])))
