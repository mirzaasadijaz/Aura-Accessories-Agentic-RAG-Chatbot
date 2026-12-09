// Renders the demo store from the same public, read-only API the assistant uses.
(function () {
  "use strict";
  var AVAILABILITY = { in_stock: "In stock", low_stock: "Only a few left", out_of_stock: "Out of stock" };
  var products = [];
  var active = "All";

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (attrs[k] === null || attrs[k] === undefined) return;
      if (k === "text") node.textContent = attrs[k];
      else if (k === "className") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) node.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return node;
  }

  function renderProducts() {
    var grid = document.getElementById("products");
    grid.textContent = "";
    products.filter(function (p) { return active === "All" || p.category === active; }).forEach(function (p) {
      grid.appendChild(el("article", { className: "product", id: "product-" + p.id }, [
        el("img", { src: p.image_url, alt: p.name, loading: "lazy", width: "400", height: "400" }),
        el("div", { className: "body" }, [
          el("span", { className: "cat", text: p.category }),
          el("h3", { text: p.name }),
          el("span", { className: "price", text: p.price_label }),
          el("span", { className: "stock " + p.availability, text: AVAILABILITY[p.availability] }),
          el("p", { className: "desc", text: p.description }),
          p.colors.length ? el("span", { className: "opts", text: "Colors: " + p.colors.join(", ") }) : null,
          p.sizes.length ? el("span", { className: "opts", text: "Sizes: " + p.sizes.join(", ") }) : null
        ])
      ]));
    });
  }

  function renderFilters(categories) {
    var box = document.getElementById("filters");
    ["All"].concat(categories).forEach(function (cat) {
      var b = el("button", { type: "button", "aria-pressed": String(cat === active), text: cat });
      b.addEventListener("click", function () {
        active = cat;
        Array.prototype.forEach.call(box.children, function (x) { x.setAttribute("aria-pressed", String(x.textContent === cat)); });
        renderProducts();
      });
      box.appendChild(b);
    });
  }

  function renderMarkdown(container, body) {
    var list = null;
    body.split("\n").forEach(function (line) {
      if (/^#\s/.test(line) || /^>\s/.test(line)) return;
      if (/^##\s/.test(line)) { list = null; container.appendChild(el("h4", { text: line.replace(/^##\s+/, "") })); return; }
      var bullet = /^\s*-\s+(.*)$/.exec(line);
      if (bullet) {
        if (!list) { list = el("ul"); container.appendChild(list); }
        list.appendChild(el("li", { text: bullet[1] }));
        return;
      }
      list = null;
      if (line.trim()) container.appendChild(el("p", { text: line }));
    });
  }

  function renderPolicies(policies) {
    var box = document.getElementById("policy-list");
    policies.forEach(function (doc) {
      var anchor = (doc.source_url || "").split("#")[1] || ("policy-" + doc.doc_id);
      var card = el("article", { className: "policy", id: anchor }, [
        el("h3", { text: doc.title }),
        doc.last_updated ? el("span", { className: "updated", text: "Last updated " + doc.last_updated }) : null
      ]);
      renderMarkdown(card, doc.body || "");
      box.appendChild(card);
    });
    if (location.hash) {
      var target = document.getElementById(location.hash.slice(1));
      if (target) target.scrollIntoView();
    }
  }

  fetch("/api/products").then(function (r) { return r.json(); }).then(function (data) {
    products = data.products || [];
    document.getElementById("products-status").remove();
    renderFilters(data.categories || []);
    renderProducts();
    return fetch("/api/policies");
  }).then(function (r) { return r.json(); }).then(function (data) {
    renderPolicies(data.policies || []);
  }).catch(function () {
    var status = document.getElementById("products-status");
    if (status) status.textContent = "The demo store couldn't load. Is the API running?";
  });

  document.getElementById("open-chat").addEventListener("click", function () {
    if (window.AuraAssistant) window.AuraAssistant.open();
  });
})();
