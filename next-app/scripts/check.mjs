import assert from "node:assert/strict";
// Use the HTML parser bundled with the pinned Next.js version.
import parser from "next/dist/compiled/node-html-parser/index.js";

const base = process.env.NEXT_SPIKE_URL || "http://127.0.0.1:3000";
const health = await fetch(`${base}/api/health`);
assert.equal(health.status, 200);
const status = await health.json();
assert.equal(status.purpose, "pydantic-next-spike");
assert.equal(status.ready, true);
assert.ok(Number.parseInt(status.node.slice(1), 10) >= 22, "Next.js preview requires Node 22 or newer");

const page = await fetch(base);
assert.equal(page.status, 200);
const root = parser.parse(await page.text());
for (const node of root.querySelectorAll("script, style, template, [hidden]")) node.remove();
assert.ok(root.querySelector("h1")?.text.trim(), "Missing heading");
const collection = root.querySelector("section#collection");
assert.ok(collection, "Missing collection");
assert.ok(collection.querySelector('button[aria-pressed="true"]'), "Missing active filter");
assert.ok(collection.querySelector("article h3 button")?.text.trim(), "Missing product");
assert.ok(root.querySelector("button.basket-button"), "Missing basket");
console.log("Next.js health and server-rendered storefront checks passed.");
