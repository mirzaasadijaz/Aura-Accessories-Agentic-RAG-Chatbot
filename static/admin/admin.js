// Admin console. The token is kept in sessionStorage for this tab only and sent as a Bearer header.
(function () {
  "use strict";
  var KEY = "aura-admin-token";
  var $ = function (id) { return document.getElementById(id); };

  function token() { return sessionStorage.getItem(KEY) || ""; }
  function api(path, options) {
    options = options || {};
    options.headers = Object.assign({ Authorization: "Bearer " + token() }, options.headers || {});
    return fetch(path, options).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.status === 401 || res.status === 403) { signOut(data.detail || "Signed out."); throw new Error("auth"); }
        return { ok: res.ok, data: data };
      });
    });
  }
  function show(id, value) {
    var box = $(id);
    box.hidden = false;
    box.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  }
  function signOut(message) {
    sessionStorage.removeItem(KEY);
    $("workspace").hidden = true;
    $("signin").hidden = false;
    $("signin-status").textContent = message || "";
  }
  function refresh() {
    api("/admin/api/status").then(function (res) {
      show("status-box", res.data);
      var list = $("doc-list");
      list.textContent = "";
      ((res.data.knowledge || {}).documents || []).forEach(function (doc) {
        var li = document.createElement("li");
        li.textContent = doc.title + " (" + doc.doc_id + ", " + doc.category + ")";
        var del = document.createElement("button");
        del.type = "button";
        del.textContent = "Remove";
        del.addEventListener("click", function () {
          if (!window.confirm("Remove " + doc.title + " from the knowledge base?")) return;
          api("/admin/api/knowledge/" + encodeURIComponent(doc.doc_id) + "/delete", { method: "POST" })
            .then(function (r) { show("doc-result", r.data); refresh(); });
        });
        li.appendChild(del);
        list.appendChild(li);
      });
    }).catch(function () {});
  }
  function enter() {
    $("signin").hidden = true;
    $("workspace").hidden = false;
    refresh();
  }

  $("signin-form").addEventListener("submit", function (e) {
    e.preventDefault();
    sessionStorage.setItem(KEY, $("token").value.trim());
    $("token").value = "";
    api("/admin/api/status").then(function (res) { if (res.ok) enter(); }).catch(function () {});
  });
  $("signout").addEventListener("click", function () { signOut(""); });

  var dryRun = "true";
  Array.prototype.forEach.call(document.querySelectorAll("#catalog-form button"), function (b) {
    b.addEventListener("click", function () { dryRun = b.getAttribute("data-dry-run"); });
  });
  $("catalog-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var form = new FormData();
    form.append("file", $("catalog-file").files[0]);
    form.append("dry_run", dryRun);
    show("catalog-result", "Uploading…");
    api("/admin/api/catalog", { method: "POST", body: form }).then(function (r) { show("catalog-result", r.data); refresh(); }).catch(function () {});
  });

  $("doc-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var form = new FormData();
    form.append("file", $("doc-file").files[0]);
    form.append("title", $("doc-title").value);
    form.append("category", $("doc-category").value);
    form.append("source_url", $("doc-url").value);
    show("doc-result", "Uploading and indexing…");
    api("/admin/api/knowledge", { method: "POST", body: form }).then(function (r) { show("doc-result", r.data); refresh(); }).catch(function () {});
  });

  $("reindex").addEventListener("click", function () {
    show("doc-result", "Rebuilding…");
    api("/admin/api/reindex", { method: "POST" }).then(function (r) { show("doc-result", r.data); refresh(); }).catch(function () {});
  });

  if (token()) enter();
})();
