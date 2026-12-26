"use client";

import { useEffect } from "react";
import { locateMarkers } from "./previewMarkers.mjs";
import styles from "./PreviewAnnotations.module.css";

const workbenches = new Set(["http://127.0.0.1:7948", "http://localhost:7948"]);
const interactive = "button, a, [role=button], [role=link], summary";
const excluded = "input, textarea, select, [contenteditable], [data-private], nextjs-portal";

function targetFor(element) {
  if (!(element instanceof Element) || element.closest(excluded)) return null;
  const target = element.closest(interactive) ||
    element.closest('img, svg, [role=img], h1,h2,h3,h4,h5,h6, p, li, label, blockquote, figcaption') ||
    element;
  if (target === document.body || target === document.documentElement) return null;
  return target;
}

function selectorFor(element) {
  const parts = [];
  for (let node = element; node && node !== document.body && parts.length < 12; node = node.parentElement) {
    if (/^[a-zA-Z][\w-]{0,64}$/.test(node.id) && document.getElementById(node.id) === node) {
      parts.unshift("#" + node.id);
      break;
    }
    const siblings = Array.from(node.parentElement.children).filter(el => el.localName === node.localName);
    const index = siblings.length > 1 ? ":nth-of-type(" + (siblings.indexOf(node) + 1) + ")" : "";
    parts.unshift(node.localName + index);
  }
  return parts.join(" > ");
}

function describe(element) {
  const name = element.getAttribute("alt") || element.getAttribute("aria-label");
  // Never read field values, editable descendants or the preview's query parameters.
  const text = name || (!element.querySelector(excluded) && element.innerText) || "";
  return {
    tag: element.localName,
    text: text.replace(/\s+/g, " ").trim().slice(0, 96),
    selector: selectorFor(element),
    path: location.pathname,
  };
}

// A list can be filtered or sorted between picks. Never move an existing
// annotation onto a different result that has inherited its position.
function matchesPick(item, element) {
  return !element.closest(excluded) && item.tag === element.localName && item.text === describe(element).text;
}

function outline() {
  const frame = document.createElement("div");
  frame.className = styles.frame;
  frame.setAttribute("aria-hidden", "true");
  frame.append(document.createElement("span"));
  return frame;
}

function position(frame, target) {
  if (!target?.isConnected || !target.getClientRects().length) return frame.remove();
  const rect = target.getBoundingClientRect();
  if (rect.bottom < 0 || rect.top > innerHeight || rect.right < 0 || rect.left > innerWidth) return frame.remove();
  Object.assign(frame.style, {
    left: rect.left - 3 + "px", top: rect.top - 3 + "px",
    width: rect.width + 6 + "px", height: rect.height + 6 + "px",
  });
  const label = frame.firstChild;
  label.style.top = rect.top > 34 ? "-27px" : "4px";
  label.style.right = "2px";
  if (!frame.isConnected) document.body.append(frame);
  if (rect.right < label.offsetWidth + 6) label.style.right = rect.right - label.offsetWidth - 6 + "px";
}

export default function PreviewAnnotations() {
  useEffect(() => {
    if (window.parent === window) return;
    let origin, round, picking = false, hover = null;
    const hoverFrame = outline();
    hoverFrame.classList.add(styles.hover);
    const marked = new Map();
    let references = [], revision, lastValidation;

    function post(type, data = {}) {
      window.parent.postMessage({ type, ...data }, origin);
    }
    function draw() {
      for (const [element, frame] of marked) position(frame, element);
      if (!picking || !hover || marked.has(hover)) return hoverFrame.remove();
      hoverFrame.firstChild.textContent = hover.localName.toUpperCase() + "  ·  点击选取";
      position(hoverFrame, hover);
    }
    const observer = new ResizeObserver(draw);
    const changes = new MutationObserver(syncMarkers);
    // The chat draft owns the list. Clicks only request a toggle, and the
    // same update paints both a new pick and a removal in the composer.
    function syncMarkers() {
      // Updating the overlay also changes the DOM. Observe only between draws.
      changes.disconnect();
      const {targets, invalid} = locateMarkers(references, location.pathname, document, matchesPick);
      for (const [element, number] of targets) {
        const frame = marked.get(element) || outline();
        frame.firstChild.textContent = "#" + number + "  ·  " + element.localName.toUpperCase();
        if (!marked.has(element)) observer.observe(element);
        marked.set(element, frame);
      }
      for (const [element, frame] of marked) {
        if (!targets.has(element)) {
          frame.remove();
          marked.delete(element);
          observer.unobserve(element);
        }
      }
      draw();
      if (references.length) changes.observe(document.body, {
        subtree: true, childList: true, characterData: true,
        attributeFilter: ["id", "aria-label", "alt", "data-filtered-ids", "data-private", "contenteditable"],
      });
      const validation = JSON.stringify([revision, invalid]);
      if (validation !== lastValidation) {
        lastValidation = validation;
        post("spike-annotation-validation", { revision, invalid });
      }
    }
    function mode(enabled) {
      picking = enabled;
      hover = null;
      document.documentElement.classList.toggle(styles.picking, enabled);
      if (enabled) syncMarkers();
      else draw();
    }
    function receive(event) {
      if (event.source !== window.parent || !workbenches.has(event.origin)) return;
      const data = event.data;
      if (data?.type === "spike-annotation-hello") {
        origin = event.origin;
        post("spike-annotation-ready", { multi: true, validation: true });
      }
      if (origin !== event.origin) return;
      if (data?.type === "spike-annotation-mode") {
        round = data.round;
        mode(data.enabled === true);
        if (!picking) post("spike-annotation-closed", { round });
      }
      if (data?.type === "spike-annotation-list" && Array.isArray(data.items)) {
        references = data.items;
        revision = data.revision;
        syncMarkers();
      }
    }
    function move(event) {
      if (!picking) return;
      const next = targetFor(event.target);
      if (next !== hover) { hover = next; draw(); }
    }
    function leave() {
      if (picking) { hover = null; draw(); }
    }
    function cancel(event) {
      if (!picking || event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      mode(false);
      post("spike-annotation-mode", { enabled: false, round });
    }
    function intercept(event) {
      if (!picking) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (event.type !== "click") return;
      const target = targetFor(event.target);
      if (!target) return;
      hover = null;
      hoverFrame.remove();
      const item = describe(target);
      const previous = references.find(old => old.path === item.path && old.selector === item.selector);
      if (item.selector.length > 512 || document.querySelectorAll(item.selector).length !== 1 ||
          (previous && !matchesPick(previous, target))) {
        post("spike-annotation-uncertain");
        return;
      }
      post("spike-selection", { ...item, round });
    }

    const events = new AbortController();
    function on(type, handler) {
      window.addEventListener(type, handler, { capture: true, signal: events.signal });
    }
    on("message", receive);
    on("pointerover", move);
    on("focusin", move);
    on("pointerout", e => { if (!e.relatedTarget) leave(); });
    on("scroll", draw);
    on("resize", draw);
    on("keydown", cancel);
    for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click", "auxclick"]) on(type, intercept);
    // The parent's load event can fire before React hydration. Request the handshake again.
    const host = location.ancestorOrigins?.[0] || (document.referrer && new URL(document.referrer).origin);
    if (workbenches.has(host)) window.parent.postMessage({ type: "spike-annotation-init" }, host);
    return () => {
      events.abort();
      observer.disconnect();
      changes.disconnect();
      document.documentElement.classList.remove(styles.picking);
      hoverFrame.remove();
      for (const frame of marked.values()) frame.remove();
    };
  }, []);

  return null;
}
