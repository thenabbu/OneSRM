/* Faculty tab: clipboard only. Everything else on the tab is a plain form, so
   this file is enhancement and never the mechanism. Idempotent and re-scanned
   on soft navigation, because softNav swaps the route region without
   re-executing its scripts (DESIGN §10.17). */
(function () {
  "use strict";

  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    // insecure context / older browser: the tab is served over TLS in prod, but
    // a local dev checkout on http would otherwise have a dead button
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } finally { document.body.removeChild(ta); }
    return Promise.resolve();
  }

  function wire(root) {
    var nodes = root.querySelectorAll("[data-copy]");
    for (var i = 0; i < nodes.length; i++) {
      var btn = nodes[i];
      if (btn.dataset.copyWired) continue;
      btn.dataset.copyWired = "1";
      btn.addEventListener("click", function (ev) {
        var el = ev.currentTarget;
        copy(el.dataset.copy).then(function () {
          var old = el.textContent;
          el.textContent = "Copied";
          setTimeout(function () { el.textContent = old; }, 1200);
        });
      });
    }
  }

  wire(document);
  document.addEventListener("osrm:route-swapped", function () { wire(document); });
})();
