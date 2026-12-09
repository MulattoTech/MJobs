/* Keep the reader's place when a polling response changes a panel. */
(() => {
  "use strict";
  const tracked = "details, [data-view-key], [data-id], [data-view-scroll], [id]";
  const markupByPanel = new WeakMap();

  function index(root) {
    const elements = new Map();
    const keys = new Map();
    const occurrences = new Map();
    for (const node of root.querySelectorAll(tracked)) {
      const parent = node.parentElement.closest(tracked);
      const label = node.dataset.viewKey ?? node.dataset.key ?? node.dataset.id ?? node.id;
      const prefix = `${keys.get(parent) ?? ""}/${node.localName}:${label}`;
      const ordinal = occurrences.get(prefix) ?? 0;
      occurrences.set(prefix, ordinal + 1);
      const key = `${prefix}:${ordinal}`;
      elements.set(key, node);
      keys.set(node, key);
    }
    return {elements, keys};
  }

  function replace(root, content) {
    markupByPanel.delete(root);
    const before = index(root);
    const viewport = document.documentElement;
    const anchor = document.elementFromPoint(Math.round(viewport.clientWidth / 2),
      Math.min(140, viewport.clientHeight - 1))?.closest(tracked);
    const anchorTop = anchor?.getBoundingClientRect().top;
    const scroll = {left: window.scrollX, top: window.scrollY, behavior: "instant"};
    const focus = document.activeElement;
    const focusKey = before.keys.get(focus?.closest(tracked));
    const focusSummary = focus?.localName === "summary";
    const paneScroll = [root.scrollLeft, root.scrollTop];
    const states = new Map();
    for (const [key, element] of before.elements) {
      if (element.matches("details, [data-view-scroll]")) {
        states.set(key, [element.open, element.scrollLeft, element.scrollTop]);
      }
    }
    if (typeof content === "string") root.innerHTML = content;
    else root.replaceChildren(content);
    const after = index(root).elements;
    for (const [key, [open]] of states) {
      const element = after.get(key);
      if (element && typeof open === "boolean") element.open = open;
    }
    for (const [key, [, left, top]] of states) {
      if (left || top) after.get(key)?.scrollTo(left, top);
    }
    if (paneScroll[0] || paneScroll[1]) root.scrollTo(...paneScroll);
    const restoredAnchor = anchor?.isConnected ? anchor : after.get(before.keys.get(anchor));
    if (restoredAnchor && anchorTop != null) {
      const delta = restoredAnchor.getBoundingClientRect().top - anchorTop;
      if (delta) window.scrollBy({top: delta, behavior: "instant"});
    } else if (window.scrollY !== scroll.top) {
      window.scrollTo(scroll);
    }
    const restoredFocus = after.get(focusKey);
    if (restoredFocus && !focus?.isConnected) {
      (focusSummary ? restoredFocus.querySelector(":scope > summary") : restoredFocus)?.focus({preventScroll: true});
    }
  }

  function render(root, html) {
    if (markupByPanel.get(root) === html) return;
    replace(root, html);
    markupByPanel.set(root, html);
  }

  window.MJobsMissionView = {replace, render};
})();
