import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { compileFunction } from "node:vm";

// Use the chat build's locked dependencies. The offline checks need no Next.js install.
const require = createRequire(new URL("../chat-ui/package.json", import.meta.url));
const { createElement } = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const { outputFiles } = require("esbuild").buildSync({
  entryPoints: [fileURLToPath(new URL("../next-app/components/TeaStore.jsx", import.meta.url))],
  bundle: true,
  packages: "external",
  platform: "node",
  jsx: "automatic",
  write: false,
});
const compiled = {};
compileFunction(outputFiles[0].text, ["module", "require"])(compiled, require);
const { TeaDetail } = compiled.exports;

test("an identical button in another product's detail dialog has a different annotation anchor", () => {
  function anchor(id, name) {
    const product = { id, name, price: 128 };
    const html = renderToStaticMarkup(createElement(TeaDetail, { product }));
    const dialog = html.match(/<section\b[^>]*role="dialog"[^>]*>[\s\S]*?<\/section>/)?.[0];
    assert.match(dialog, /<button[^>]*>加入茶篮<\/button>/);
    const key = dialog.match(/^<section\b[^>]*\bid="([^"]+)"/)?.[1];
    assert.match(key, /^[a-zA-Z][\w-]{0,64}$/);
    return key;
  }

  const first = anchor(1, "春日绿茶");
  assert.notEqual(anchor(2, "山岚乌龙"), first);
  assert.equal(anchor(1, "春日绿茶"), first);
});
