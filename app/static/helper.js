/* Helper tab: reload the page once a background fetch has landed.
   Each pending alert carries the URL to ask (data-helper-poll); this script
   only waits and asks. IIFE, no deps, never throws — with JavaScript off the
   tab still works, it just doesn't refresh itself. */
(() => {
  if (window.__osrmHelperPoll) return;   // a second <script> tag must be inert
  window.__osrmHelperPoll = true;

  var EVERY = 2500, MAX = 40, BACKOFF = 5000;
  var seen = Object.create(null);
  var reloaded = false;
  var watchers = [];

  function watch(el) {
    var url = el.getAttribute('data-helper-poll');
    if (!url || seen[url]) return;
    seen[url] = true;
    var w = {
      url: url,
      el: el,
      here: location.pathname + location.search,
      attempts: 0,
      alive: true
    };
    watchers.push(w);

    function tick() {
      if (!w.alive || reloaded || w.attempts >= MAX) return;
      // The element was swapped away by soft navigation, or the user moved to
      // another route: stop. Reloading here would yank them off that page.
      if (!el.isConnected || (location.pathname + location.search) !== w.here) {
        w.alive = false;
        return;
      }
      if (document.hidden) { setTimeout(tick, EVERY); return; }  // skip, not stop
      w.attempts += 1;
      fetch(url, {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store'
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && (d.ready === true || d.catalog === true)) {
            if (w.alive && !reloaded) { reloaded = true; location.reload(); }
            return;
          }
          setTimeout(tick, EVERY);
        })
        .catch(function () { setTimeout(tick, BACKOFF); });  // offline? slower
    }
    setTimeout(tick, EVERY);
  }

  function scan() {
    var els = document.querySelectorAll('[data-helper-poll]');
    for (var i = 0; i < els.length; i += 1) {
      try { watch(els[i]); } catch (e) { /* never throws */ }
    }
  }

  function init() {
    scan();
    // Soft navigation swaps the route markup and does not re-run this file, so
    // a fresh pending alert is picked up from the event instead. Watchers for
    // the old markup are cancelled first; otherwise one would reload whatever
    // page the user moved to when its old endpoint became ready.
    document.addEventListener('osrm:route-swapped', function () {
      for (var i = 0; i < watchers.length; i += 1) watchers[i].alive = false;
      watchers = [];
      seen = Object.create(null);
      reloaded = false;
      scan();
    });
  }

  try {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  } catch (e) { /* nothing to do */ }
})();
