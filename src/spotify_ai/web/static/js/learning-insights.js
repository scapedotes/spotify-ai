/* Roadmap v6 P3.4 · "What SpotRecap Learned" narrative with honest provenance. */
(function () {
  "use strict";
  var root = document.querySelector("[data-testid='insights-learned']");
  if (!root) return;
  var list = root.querySelector("[data-learned-items]");
  var narrative = root.querySelector("[data-learned-narrative]");
  var badge = root.querySelector("[data-learned-provenance]");

  function esc(value) {
    var div = document.createElement("div");
    div.appendChild(document.createTextNode(value == null ? "" : String(value)));
    return div.innerHTML;
  }

  fetch("/api/learning/narrative", { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      if (!data) throw new Error("unavailable");
      if (badge) badge.textContent = data.provenance || "Local Memory (pgvector)";
      if (narrative) narrative.textContent = data.narrative || "";
      if (!list) return;
      list.innerHTML = "";
      (data.items || []).forEach(function (item) {
        var li = document.createElement("li");
        li.className = "learned-item";
        li.setAttribute("data-learned-id", item.id);
        li.innerHTML =
          '<span class="learned-item-text">' + esc(item.text) + "</span>" +
          '<span class="learned-item-meta">' +
          esc((item.type || "memory").replace(/_/g, " ")) +
          (item.pinned ? " · pinned" : "") + " · " + esc(item.provenance || data.provenance || "") +
          "</span>";
        list.appendChild(li);
      });
    })
    .catch(function () {
      if (narrative) narrative.textContent = "What SpotRecap learned is unavailable right now.";
    });
})();
