/*!
 * Aura Assistant chat widget
 * Embed with:
 *   <script src="https://YOUR-API-HOST/static/widget/aura-widget.js"
 *           data-brand="Your Store" data-accent="#8b5e3c" defer></script>
 *
 * Options (data-* attributes or window.AuraAssistantConfig):
 *   api-base     Base URL of the Aura API (default: the origin this script is served from)
 *   brand        Name shown in the header
 *   accent       Accent color (hex or rgb())
 *   welcome      Welcome message
 *   position     "right" (default) or "left"
 *   mode         "floating" (default) or "inline"
 *   target       CSS selector of the container for inline mode
 *   open         "true" to start expanded
 *   suggestions  Suggested questions separated by "|"
 *
 * Security: the widget never holds API keys. All model calls happen on the server.
 * Assistant text is rendered with DOM APIs (textContent), never innerHTML.
 */
(function () {
  "use strict";
  if (window.AuraAssistant && window.AuraAssistant._loaded) return;

  var script = document.currentScript;
  var ds = (script && script.dataset) || {};
  var user = window.AuraAssistantConfig || {};
  var scriptOrigin = script && script.src ? new URL(script.src, location.href).origin : location.origin;

  function pick(key, fallback) {
    if (user[key] !== undefined && user[key] !== null && user[key] !== "") return user[key];
    if (ds[key] !== undefined && ds[key] !== "") return ds[key];
    return fallback;
  }
  function sanitizeColor(value) {
    value = String(value || "").trim();
    if (/^#[0-9a-f]{3,8}$/i.test(value)) return value;
    if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(,\s*(0|1|0?\.\d+))?\s*\)$/i.test(value)) return value;
    return null;
  }

  var cfg = {
    apiBase: String(pick("apiBase", scriptOrigin)).replace(/\/+$/, ""),
    brand: String(pick("brand", "Aura Assistant")).slice(0, 60),
    accent: sanitizeColor(pick("accent", "")) || "#8b5e3c",
    welcome: String(pick("welcome", "Hi! I can check prices and stock, suggest products within your budget, and answer questions about shipping, returns and sizing.")).slice(0, 400),
    position: pick("position", "right") === "left" ? "left" : "right",
    mode: pick("mode", "floating") === "inline" ? "inline" : "floating",
    target: pick("target", null),
    open: String(pick("open", "false")) === "true",
    suggestions: Array.isArray(user.suggestions) ? user.suggestions : (ds.suggestions ? ds.suggestions.split("|") : null)
  };

  var server = { handoff_enabled: true, handoff_mode: "demo", max_input_chars: 800, demo_data: false, suggested_questions: [] };
  var SESSION_KEY = "aura:" + cfg.apiBase + ":session";
  var HISTORY_KEY = "aura:" + cfg.apiBase + ":history";
  var SESSION_TTL_MS = 55 * 60 * 1000;
  var REQUEST_TIMEOUT_MS = 60000;

  // ---------------------------------------------------------------- storage
  function storageGet(store, key) {
    try { return JSON.parse(store.getItem(key)); } catch (e) { return null; }
  }
  function storageSet(store, key, value) {
    try { store.setItem(key, JSON.stringify(value)); } catch (e) { /* private mode */ }
  }
  function randomId() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "");
    var bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  function getSessionId() {
    var saved = storageGet(localStorage, SESSION_KEY);
    if (saved && saved.id && Date.now() - saved.ts < SESSION_TTL_MS) {
      storageSet(localStorage, SESSION_KEY, { id: saved.id, ts: Date.now() });
      return saved.id;
    }
    var id = randomId();
    storageSet(localStorage, SESSION_KEY, { id: id, ts: Date.now() });
    try { sessionStorage.removeItem(HISTORY_KEY); } catch (e) { /* ignore */ }
    return id;
  }
  function setSessionId(id) { storageSet(localStorage, SESSION_KEY, { id: id, ts: Date.now() }); }
  var history = storageGet(sessionStorage, HISTORY_KEY) || [];
  function saveHistory() { storageSet(sessionStorage, HISTORY_KEY, history.slice(-30)); }

  // ---------------------------------------------------------------- helpers
  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "text") node.textContent = value;
        else if (key === "className") node.className = value;
        else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? "" : value);
      });
    }
    (children || []).forEach(function (child) {
      if (child === null || child === undefined) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }
  function safeUrl(value) {
    if (!value) return null;
    try {
      var url = new URL(value, cfg.apiBase + "/");
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
    } catch (e) { return null; }
  }
  function icon(path) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", path);
    svg.appendChild(p);
    return svg;
  }
  var ICONS = {
    chat: "M4 4h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H8l-4 4V6a2 2 0 0 1 2-2z",
    close: "M6 6l12 12M18 6L6 18",
    minus: "M5 12h14",
    send: "M4 12l16-8-6 16-2-6-8-2z",
    reset: "M4 4v6h6M20 20v-6h-6M5.5 15a7 7 0 0 0 12.4 2M18.5 9A7 7 0 0 0 6.1 7",
    person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm-7 8a7 7 0 0 1 14 0"
  };

  // Minimal, safe markdown: paragraphs, bullet/numbered lists, **bold**, *italic*, [links](https://...)
  function appendInline(parent, text) {
    var re = /\*\*([^*]+)\*\*|\*([^*\s][^*]*)\*|\[([^\]]+)\]\(([^)\s]+)\)/g;
    var last = 0, match;
    while ((match = re.exec(text))) {
      if (match.index > last) parent.appendChild(document.createTextNode(text.slice(last, match.index)));
      if (match[1]) parent.appendChild(el("strong", { text: match[1] }));
      else if (match[2]) parent.appendChild(el("em", { text: match[2] }));
      else {
        var href = safeUrl(match[4]);
        parent.appendChild(href ? el("a", { href: href, target: "_blank", rel: "noopener noreferrer", text: match[3] })
          : document.createTextNode(match[3]));
      }
      last = re.lastIndex;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }
  function renderRich(text) {
    var frag = document.createDocumentFragment();
    var list = null;
    String(text || "").split("\n").forEach(function (raw) {
      var line = raw.replace(/\s+$/, "");
      var bullet = /^\s*[-*•]\s+(.*)$/.exec(line);
      var numbered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
      if (bullet || numbered) {
        var type = bullet ? "UL" : "OL";
        if (!list || list.tagName !== type) { list = document.createElement(type); frag.appendChild(list); }
        var li = document.createElement("li");
        appendInline(li, (bullet || numbered)[1]);
        list.appendChild(li);
        return;
      }
      list = null;
      if (!line.trim()) return;
      var p = document.createElement("p");
      appendInline(p, line);
      frag.appendChild(p);
    });
    return frag;
  }

  var AVAILABILITY = { in_stock: "In stock", low_stock: "Only a few left", out_of_stock: "Out of stock" };

  function productCard(product) {
    var img = safeUrl(product.image_url);
    var link = safeUrl(product.product_url);
    var colors = (product.colors || []).join(", ");
    var sizes = (product.sizes || []).join(", ");
    return el("article", { className: "card" }, [
      img ? el("img", { src: img, alt: "", loading: "lazy", width: "72", height: "72" }) : el("div", { className: "img-fallback", "aria-hidden": "true", text: (product.name || "?").charAt(0) }),
      el("div", { className: "card-body" }, [
        el("h4", { text: product.name }),
        el("p", { className: "price", text: product.price_label }),
        el("span", { className: "badge " + (product.availability || ""), text: AVAILABILITY[product.availability] || "" }),
        colors ? el("p", { className: "opts", text: "Colors: " + colors }) : null,
        sizes ? el("p", { className: "opts", text: "Sizes: " + sizes }) : null,
        link ? el("a", { className: "view", href: link, target: "_top", text: "View product" }) : null
      ])
    ]);
  }

  // ---------------------------------------------------------------- styles
  var CSS = "\
:host{all:initial}\
*{box-sizing:border-box}\
.wrap{--accent:" + cfg.accent + ";font-family:system-ui,-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.45;color:#1f2328}\
.launcher{position:fixed;bottom:20px;" + cfg.position + ":20px;width:60px;height:60px;border-radius:50%;border:0;background:var(--accent);color:#fff;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.22);display:flex;align-items:center;justify-content:center;z-index:2147483000;transition:transform .15s}\
.launcher:hover{transform:scale(1.05)}\
.launcher svg{width:28px;height:28px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}\
.panel{display:flex;flex-direction:column;background:#fff;overflow:hidden}\
.floating .panel{position:fixed;bottom:92px;" + cfg.position + ":20px;width:380px;max-width:calc(100vw - 32px);height:600px;max-height:calc(100vh - 120px);border-radius:18px;box-shadow:0 16px 48px rgba(0,0,0,.22);z-index:2147483001}\
.inline .panel{width:100%;height:100%;min-height:520px;border-radius:18px;border:1px solid #e6e1dc}\
.panel[hidden]{display:none}\
header{display:flex;align-items:center;gap:10px;padding:12px 12px 12px 16px;background:var(--accent);color:#fff}\
.avatar{width:36px;height:36px;border-radius:50%;background:rgba(255,255,255,.2);display:flex;align-items:center;justify-content:center;font-weight:700}\
.title{flex:1;min-width:0}\
.title strong{display:block;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}\
.title span{font-size:12px;opacity:.85}\
.icon-btn{background:transparent;border:0;color:inherit;width:34px;height:34px;border-radius:8px;cursor:pointer;display:flex;align-items:center;justify-content:center}\
.icon-btn:hover{background:rgba(255,255,255,.15)}\
.icon-btn svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}\
button:focus-visible,a:focus-visible,textarea:focus-visible,input:focus-visible{outline:3px solid #1a73e8;outline-offset:2px}\
.demo-note{background:#fff7e6;color:#6b4a00;font-size:12px;padding:6px 14px;border-bottom:1px solid #f1e3c4}\
.log{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:12px;background:#faf8f6}\
.msg{max-width:88%;display:flex;flex-direction:column;gap:8px}\
.msg.user{align-self:flex-end}\
.bubble{padding:10px 14px;border-radius:16px;word-wrap:break-word;overflow-wrap:anywhere}\
.user .bubble{background:var(--accent);color:#fff;border-bottom-right-radius:4px;white-space:pre-wrap}\
.bot .bubble{background:#fff;border:1px solid #ece7e2;border-bottom-left-radius:4px}\
.bubble p{margin:0 0 6px}.bubble p:last-child{margin-bottom:0}\
.bubble ul,.bubble ol{margin:4px 0 6px;padding-left:20px}\
.bubble a{color:var(--accent)}\
.error .bubble{background:#fff1f0;border-color:#f3c7c3;color:#8a1f11}\
.cards{display:flex;gap:8px;overflow-x:auto;padding-bottom:4px}\
.card{flex:0 0 240px;display:flex;gap:10px;background:#fff;border:1px solid #ece7e2;border-radius:12px;padding:10px}\
.card img,.img-fallback{width:72px;height:72px;border-radius:8px;object-fit:cover;background:#f1ece7;flex:none;display:flex;align-items:center;justify-content:center;font-weight:700;color:#8a7b6e}\
.card-body{min-width:0;display:flex;flex-direction:column;gap:2px}\
.card h4{margin:0;font-size:14px;line-height:1.25}\
.price{margin:0;font-weight:700}\
.badge{align-self:flex-start;font-size:11px;padding:1px 8px;border-radius:999px;background:#e8f5e9;color:#1e6b2a}\
.badge.low_stock{background:#fff4e0;color:#8a5a00}.badge.out_of_stock{background:#f3f3f3;color:#666}\
.opts{margin:0;font-size:12px;color:#5f5a55;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}\
.view{font-size:12px;color:var(--accent);font-weight:600}\
.verified{font-size:11px;color:#6a645e;margin:0}\
.sources{font-size:12px;color:#5f5a55;display:flex;flex-wrap:wrap;gap:6px;align-items:center}\
.sources a,.sources span.src{background:#fff;border:1px solid #e3ddd7;border-radius:999px;padding:2px 9px;color:#4a4540;text-decoration:none}\
.sources a:hover{border-color:var(--accent)}\
.chip-row{display:flex;flex-wrap:wrap;gap:6px}\
.chip{background:#fff;border:1px solid var(--accent);color:var(--accent);border-radius:999px;padding:6px 12px;font-size:13px;cursor:pointer;font-family:inherit}\
.chip:hover{background:var(--accent);color:#fff}\
.small-btn{align-self:flex-start;background:#fff;border:1px solid #d9d2cb;border-radius:8px;padding:6px 12px;cursor:pointer;font:inherit;font-size:13px}\
.typing{display:flex;gap:4px;padding:14px}\
.typing i{width:7px;height:7px;border-radius:50%;background:#a59a90;animation:b 1.2s infinite}\
.typing i:nth-child(2){animation-delay:.15s}.typing i:nth-child(3){animation-delay:.3s}\
@keyframes b{0%,80%,100%{opacity:.3;transform:translateY(0)}40%{opacity:1;transform:translateY(-3px)}}\
@media (prefers-reduced-motion:reduce){.typing i{animation:none}.launcher{transition:none}}\
form.composer{display:flex;gap:8px;padding:10px;border-top:1px solid #ece7e2;background:#fff;align-items:flex-end}\
textarea{flex:1;resize:none;border:1px solid #d9d2cb;border-radius:12px;padding:10px 12px;font:inherit;max-height:120px;min-height:44px}\
.send{width:44px;height:44px;border-radius:12px;border:0;background:var(--accent);color:#fff;cursor:pointer;display:flex;align-items:center;justify-content:center}\
.send:disabled{opacity:.5;cursor:not-allowed}\
.send svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linejoin:round}\
.footnote{font-size:11px;color:#7a736c;text-align:center;padding:0 10px 8px;background:#fff}\
.counter{font-size:11px;color:#8a1f11;text-align:right;padding:0 12px;background:#fff}\
.handoff{flex:1;overflow-y:auto;padding:16px;background:#faf8f6}\
.handoff h3{margin:0 0 4px;font-size:17px}\
.handoff p.lead{margin:0 0 12px;color:#5f5a55;font-size:13px}\
.handoff label{display:block;font-size:13px;font-weight:600;margin-bottom:10px}\
.handoff input[type=text],.handoff input[type=email],.handoff textarea{display:block;width:100%;margin-top:4px;font-weight:400}\
.handoff input[type=text],.handoff input[type=email]{border:1px solid #d9d2cb;border-radius:10px;padding:9px 12px;font:inherit}\
.handoff .check{display:flex;gap:8px;align-items:flex-start;font-weight:400}\
.handoff .check input{margin-top:3px}\
.transcript{background:#fff;border:1px solid #e3ddd7;border-radius:10px;padding:8px 10px;font-size:12px;max-height:150px;overflow:auto;margin:-4px 0 10px;white-space:pre-wrap}\
.actions{display:flex;gap:8px;justify-content:flex-end;margin-top:6px}\
.primary{background:var(--accent);color:#fff;border:0;border-radius:10px;padding:9px 16px;font:inherit;font-weight:600;cursor:pointer}\
.primary:disabled{opacity:.6}\
.secondary{background:#fff;border:1px solid #d9d2cb;border-radius:10px;padding:9px 16px;font:inherit;cursor:pointer}\
.status{font-size:13px;margin:10px 0 0}.status.err{color:#8a1f11}.status.ok{color:#1e6b2a}\
.mode-note{font-size:12px;background:#fff7e6;border:1px solid #f1e3c4;color:#6b4a00;border-radius:8px;padding:6px 10px;margin-bottom:12px}\
pre.preview{white-space:pre-wrap;font-size:12px;background:#fff;border:1px solid #e3ddd7;border-radius:10px;padding:10px;max-height:220px;overflow:auto}\
.hp{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}\
@media (max-width:480px){.floating .panel{inset:0;width:100%;max-width:none;height:100%;max-height:none;border-radius:0;bottom:0}.floating.open .launcher{display:none}}\
";

  // ---------------------------------------------------------------- build UI
  var host = el("div", { id: "aura-assistant-root" });
  var container = cfg.mode === "inline" && cfg.target ? document.querySelector(cfg.target) : null;
  if (cfg.mode === "inline" && !container) cfg.mode = "floating";
  (container || document.body).appendChild(host);
  if (container) host.style.cssText = "display:block;height:100%";
  var root = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;
  root.appendChild(el("style", { text: CSS }));

  var wrap = el("div", { className: "wrap " + cfg.mode });
  root.appendChild(wrap);

  var panelId = "aura-panel";
  var launcher = cfg.mode === "floating" ? el("button", {
    className: "launcher", type: "button", "aria-label": "Open chat with " + cfg.brand,
    "aria-expanded": "false", "aria-controls": panelId
  }, [icon(ICONS.chat)]) : null;

  var log = el("div", { className: "log", role: "log", "aria-live": "polite", "aria-relevant": "additions", tabindex: "0", "aria-label": "Conversation" });
  var textarea = el("textarea", { rows: "1", "aria-label": "Type your question", placeholder: "Ask about products, shipping, returns…", maxlength: "800" });
  var sendBtn = el("button", { className: "send", type: "submit", "aria-label": "Send message" }, [icon(ICONS.send)]);
  var counter = el("div", { className: "counter", "aria-live": "polite" });
  var composer = el("form", { className: "composer" }, [textarea, sendBtn]);
  var demoNote = el("div", { className: "demo-note", hidden: true, text: "Demo store: products, prices and policies are fictional sample data." });

  var handoffBtn = el("button", { className: "icon-btn", type: "button", "aria-label": "Talk to a human", title: "Talk to a human" }, [icon(ICONS.person)]);
  var resetBtn = el("button", { className: "icon-btn", type: "button", "aria-label": "Start a new conversation", title: "New conversation" }, [icon(ICONS.reset)]);
  var minimizeBtn = cfg.mode === "floating" ? el("button", { className: "icon-btn", type: "button", "aria-label": "Minimize chat", title: "Minimize" }, [icon(ICONS.minus)]) : null;

  var chatView = el("div", { style: "display:flex;flex-direction:column;flex:1;min-height:0" }, [
    log, counter, composer,
    el("div", { className: "footnote", text: "AI assistant · Prices and stock come from the store catalog · It can make mistakes" })
  ]);
  var handoffView = el("section", { className: "handoff", hidden: true, "aria-label": "Contact our team" });

  var panel = el("div", { className: "panel", id: panelId, role: cfg.mode === "floating" ? "dialog" : "region", "aria-label": cfg.brand + " chat", hidden: cfg.mode === "floating" }, [
    el("header", null, [
      el("div", { className: "avatar", "aria-hidden": "true", text: cfg.brand.charAt(0).toUpperCase() }),
      el("div", { className: "title" }, [el("strong", { text: cfg.brand }), el("span", { text: "Shopping & support assistant" })]),
      handoffBtn, resetBtn, minimizeBtn
    ]),
    demoNote, chatView, handoffView
  ]);
  if (launcher) wrap.appendChild(launcher);
  wrap.appendChild(panel);

  // ---------------------------------------------------------------- rendering
  var busy = false;
  var lastUserMessage = null;

  function scrollDown() { log.scrollTop = log.scrollHeight; }

  function renderUser(text) {
    log.appendChild(el("div", { className: "msg user" }, [el("div", { className: "bubble", text: text })]));
  }

  function renderBot(entry) {
    var box = el("div", { className: "msg bot" });
    var bubble = el("div", { className: "bubble" });
    bubble.appendChild(renderRich(entry.text));
    box.appendChild(bubble);
    if (entry.products && entry.products.length) {
      var cards = el("div", { className: "cards", role: "list", "aria-label": "Products" });
      entry.products.forEach(function (p) { var c = productCard(p); c.setAttribute("role", "listitem"); cards.appendChild(c); });
      box.appendChild(cards);
      box.appendChild(el("p", { className: "verified", text: "Prices and availability shown from the store catalog." }));
    }
    if (entry.sources && entry.sources.length) {
      var src = el("div", { className: "sources" }, [el("span", { text: "Sources:" })]);
      entry.sources.forEach(function (s) {
        var label = s.title + (s.section ? " · " + s.section : "");
        var href = safeUrl(s.url);
        src.appendChild(href ? el("a", { href: href, target: "_blank", rel: "noopener noreferrer", text: label }) : el("span", { className: "src", text: label }));
      });
      box.appendChild(src);
    }
    if (entry.handoff && server.handoff_enabled) {
      box.appendChild(el("button", { className: "small-btn", type: "button", text: "Contact our team", onclick: function () { showHandoff(); } }));
    }
    log.appendChild(box);
  }

  function renderSuggestions() {
    var list = cfg.suggestions || server.suggested_questions || [];
    if (!list.length) return;
    var row = el("div", { className: "chip-row suggestions", role: "group", "aria-label": "Suggested questions" });
    list.slice(0, 5).forEach(function (q) {
      row.appendChild(el("button", { className: "chip", type: "button", text: q, onclick: function () { send(q); } }));
    });
    log.appendChild(row);
  }

  function removeSuggestions() {
    var row = log.querySelector(".suggestions");
    if (row) row.remove();
  }

  function renderError(message, retryable) {
    var box = el("div", { className: "msg bot error" }, [el("div", { className: "bubble", role: "alert", text: message })]);
    if (retryable && lastUserMessage) {
      box.appendChild(el("button", { className: "small-btn", type: "button", text: "Retry", onclick: function () {
        box.remove();
        send(lastUserMessage, true);
      } }));
    }
    log.appendChild(box);
    scrollDown();
  }

  function renderAll() {
    log.textContent = "";
    renderBot({ text: cfg.welcome });
    history.forEach(function (entry) { entry.role === "user" ? renderUser(entry.text) : renderBot(entry); });
    if (!history.length) renderSuggestions();
    scrollDown();
  }

  // ---------------------------------------------------------------- network
  function request(path, body) {
    var controller = window.AbortController ? new AbortController() : null;
    var timer = controller ? setTimeout(function () { controller.abort(); }, REQUEST_TIMEOUT_MS) : null;
    return fetch(cfg.apiBase + path, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller ? controller.signal : undefined,
      credentials: "omit"
    }).then(function (res) {
      if (timer) clearTimeout(timer);
      return res.json().catch(function () { return {}; }).then(function (data) { return { ok: res.ok, status: res.status, data: data }; });
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  function setBusy(value) {
    busy = value;
    sendBtn.disabled = value;
    textarea.setAttribute("aria-busy", value ? "true" : "false");
  }

  function send(text, isRetry) {
    text = String(text || "").trim();
    if (!text || busy) return;
    if (text.length > server.max_input_chars) {
      renderError("Please keep your message under " + server.max_input_chars + " characters.", false);
      return;
    }
    removeSuggestions();
    lastUserMessage = text;
    if (!isRetry) {
      renderUser(text);
      history.push({ role: "user", text: text });
      saveHistory();
    }
    textarea.value = "";
    autoSize();
    var typing = el("div", { className: "msg bot", "aria-label": "Assistant is typing" }, [el("div", { className: "bubble typing" }, [el("i"), el("i"), el("i")])]);
    log.appendChild(typing);
    scrollDown();
    setBusy(true);

    request("/chat", { message: text, session_id: getSessionId() }).then(function (res) {
      typing.remove();
      if (res.ok) {
        if (res.data.session_id) setSessionId(res.data.session_id);
        var entry = { role: "bot", text: res.data.response || "", products: res.data.products || [], sources: res.data.sources || [], handoff: !!res.data.handoff_suggested };
        history.push(entry);
        saveHistory();
        renderBot(entry);
        scrollDown();
        if (entry.handoff && /human|person|team|someone|representative/i.test(text) && server.handoff_enabled) showHandoff();
      } else if (res.status === 429) {
        renderError((res.data && res.data.detail) || "You're sending messages quickly. Please wait a moment.", true);
      } else if (res.status === 422) {
        renderError((res.data && res.data.detail ? String(res.data.detail).replace(/^message:\s*/, "") : "Please rephrase your message."), false);
      } else {
        renderError("Sorry, something went wrong on our side. Please try again.", true);
      }
    }, function () {
      typing.remove();
      renderError("I couldn't reach the assistant. Check your connection and try again.", true);
    }).then(function () { setBusy(false); textarea.focus(); });
  }

  function resetConversation() {
    var old = getSessionId();
    request("/chat/reset", { session_id: old }).catch(function () { /* offline: still clear locally */ });
    try { localStorage.removeItem(SESSION_KEY); sessionStorage.removeItem(HISTORY_KEY); } catch (e) { /* ignore */ }
    history = [];
    lastUserMessage = null;
    hideHandoff();
    renderAll();
    textarea.focus();
  }

  // ---------------------------------------------------------------- hand-off
  function showHandoff() {
    if (!server.handoff_enabled) {
      renderError("Contacting the team isn't available right now.", false);
      return;
    }
    handoffView.textContent = "";
    var status = el("p", { className: "status", role: "status" });
    var transcriptBox = el("div", { className: "transcript", hidden: true, "aria-label": "Conversation summary to be shared" });
    var name = el("input", { type: "text", name: "name", maxlength: "80", autocomplete: "name" });
    var email = el("input", { type: "email", name: "email", required: true, maxlength: "254", autocomplete: "email" });
    var message = el("textarea", { name: "message", required: true, minlength: "5", maxlength: "1000", rows: "3" });
    var includeTranscript = el("input", { type: "checkbox", name: "include_transcript" });
    var consent = el("input", { type: "checkbox", name: "consent", required: true });
    var honeypot = el("input", { type: "text", name: "website", tabindex: "-1", autocomplete: "off" });
    var submit = el("button", { className: "primary", type: "submit", text: "Send request" });

    includeTranscript.addEventListener("change", function () {
      if (!includeTranscript.checked) { transcriptBox.hidden = true; return; }
      transcriptBox.hidden = false;
      transcriptBox.textContent = "Loading…";
      request("/handoff/preview", { session_id: getSessionId() }).then(function (res) {
        var lines = (res.data && res.data.transcript) || [];
        transcriptBox.textContent = lines.length ? lines.map(function (t) {
          return (t.role === "customer" ? "You: " : "Assistant: ") + t.text;
        }).join("\n") : "There is no conversation to share yet.";
      }, function () { transcriptBox.textContent = "Couldn't load the summary."; });
    });

    var form = el("form", { novalidate: true }, [
      el("h3", { text: "Contact our team" }),
      el("p", { className: "lead", text: "Share only what's needed for us to reply. Nothing is sent until you press “Send request”." }),
      server.handoff_mode === "demo" ? el("div", { className: "mode-note", text: "Demo mode: no email will actually be sent. You'll see a preview of what the team would receive." }) : null,
      el("label", null, ["Name (optional)", name]),
      el("label", null, ["Email (required, so we can reply)", email]),
      el("label", null, ["How can we help?", message]),
      el("label", { className: "check" }, [includeTranscript, el("span", { text: "Include a summary of this conversation (you can review it below)" })]),
      transcriptBox,
      el("label", { className: "check" }, [consent, el("span", { text: "I agree that the store may use these details to respond to my request." })]),
      el("div", { className: "hp", "aria-hidden": "true" }, [el("label", null, ["Leave this empty", honeypot])]),
      el("div", { className: "actions" }, [el("button", { className: "secondary", type: "button", text: "Back to chat", onclick: hideHandoff }), submit]),
      status
    ]);

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      status.className = "status err";
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email.value.trim())) { status.textContent = "Please enter a valid email address."; email.focus(); return; }
      if (message.value.trim().length < 5) { status.textContent = "Please describe how we can help."; message.focus(); return; }
      if (!consent.checked) { status.textContent = "Please confirm your consent so we can contact you."; consent.focus(); return; }
      submit.disabled = true;
      status.className = "status";
      status.textContent = "Sending…";
      request("/handoff", {
        session_id: getSessionId(), name: name.value.trim(), email: email.value.trim(), message: message.value.trim(),
        include_transcript: includeTranscript.checked, consent: consent.checked, website: honeypot.value
      }).then(function (res) {
        if (res.ok) {
          handoffView.textContent = "";
          var done = [
            el("h3", { text: "Request received" }),
            el("p", { className: "status ok", role: "status", text: "Reference: " + res.data.ticket_id + ". " + (res.data.delivered ? "Our team will reply by email." : "") })
          ];
          if (res.data.mode === "demo") {
            done.push(el("div", { className: "mode-note", text: "Demo mode: nothing was emailed. This is the message the team would receive:" }));
            done.push(el("pre", { className: "preview", text: res.data.preview || "" }));
          }
          done.push(el("div", { className: "actions" }, [el("button", { className: "primary", type: "button", text: "Back to chat", onclick: hideHandoff })]));
          done.forEach(function (n) { handoffView.appendChild(n); });
        } else {
          submit.disabled = false;
          status.className = "status err";
          status.textContent = (res.data && res.data.detail) ? String(res.data.detail) : "We couldn't send your request. Please try again later.";
        }
      }, function () {
        submit.disabled = false;
        status.className = "status err";
        status.textContent = "Network error. Please try again.";
      });
    });

    handoffView.appendChild(form);
    chatView.style.display = "none";
    handoffView.hidden = false;
    email.focus();
  }

  function hideHandoff() {
    handoffView.hidden = true;
    handoffView.textContent = "";
    chatView.style.display = "flex";
    scrollDown();
    textarea.focus();
  }

  // ---------------------------------------------------------------- open / close
  function open() {
    panel.hidden = false;
    wrap.classList.add("open");
    if (launcher) { launcher.setAttribute("aria-expanded", "true"); launcher.setAttribute("aria-label", "Close chat"); }
    scrollDown();
    setTimeout(function () { textarea.focus(); }, 30);
  }
  function close() {
    if (cfg.mode !== "floating") return;
    panel.hidden = true;
    wrap.classList.remove("open");
    if (launcher) { launcher.setAttribute("aria-expanded", "false"); launcher.setAttribute("aria-label", "Open chat with " + cfg.brand); launcher.focus(); }
  }
  function toggle() { panel.hidden ? open() : close(); }

  function autoSize() {
    textarea.style.height = "auto";
    textarea.style.height = Math.min(textarea.scrollHeight, 120) + "px";
    var remaining = server.max_input_chars - textarea.value.length;
    counter.textContent = remaining < 80 ? remaining + " characters left" : "";
  }

  if (launcher) launcher.addEventListener("click", toggle);
  if (minimizeBtn) minimizeBtn.addEventListener("click", close);
  resetBtn.addEventListener("click", resetConversation);
  handoffBtn.addEventListener("click", function () { handoffView.hidden ? showHandoff() : hideHandoff(); });
  composer.addEventListener("submit", function (e) { e.preventDefault(); send(textarea.value); });
  textarea.addEventListener("input", autoSize);
  textarea.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(textarea.value); }
  });
  wrap.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { if (!handoffView.hidden) hideHandoff(); else close(); }
  });

  // ---------------------------------------------------------------- start
  renderAll();
  request("/api/config").then(function (res) {
    if (!res.ok) return;
    server = Object.assign(server, res.data || {});
    textarea.setAttribute("maxlength", String(server.max_input_chars));
    demoNote.hidden = !server.demo_data;
    handoffBtn.hidden = !server.handoff_enabled;
    if (!history.length) { removeSuggestions(); renderSuggestions(); }
  }, function () { /* the chat still works with defaults */ });
  if (cfg.open || cfg.mode === "inline") open();

  window.AuraAssistant = { _loaded: true, open: open, close: close, toggle: toggle, reset: resetConversation, config: cfg };
})();
