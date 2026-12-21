// Lets each page work inside the app's tabs (app.html). Loaded in <head> of every page by webapp.dress.

// Pages refresh on a timer only while someone can see them: not in a hidden browser tab, on a locked phone,
// or behind another of the app's tabs. Shown again, a page that skipped a refresh does it once right away.
// (Every open page asked the transcriber for its lists every few seconds, hidden or not.) Sound already
// playing is left alone: a clip or the live stream keeps playing while the page is hidden.
(function () {
  var jobs = [];
  function inFront() {
    // Inside the app (app.html) every tab is an iframe kept open in the background; the one in front has "on".
    var f = window.frameElement;
    return !f || !f.parentNode || f.parentNode.id !== 'frames' || f.classList.contains('on');
  }
  function seen() { return !document.hidden && inFront(); }
  function shown() {
    if (!seen()) return;
    jobs.forEach(function (job) { if (job.missed) { job.missed = false; job.fn(); } });
  }
  window.pageSeen = seen;
  window.pageShown = shown;       // app.html calls it when it brings this tab to the front
  // Like setInterval(fn, ms), but fn is skipped while the page can't be seen.
  window.whileSeen = function (fn, ms) {
    var job = { fn: fn, missed: false };
    jobs.push(job);
    return setInterval(function () { if (seen()) fn(); else job.missed = true; }, ms);
  };
  document.addEventListener('visibilitychange', shown);
})();
(function () {
  // Page names that are tabs in the app. '' is the call log.
  var TABS = { '': 'calls', 'index.html': 'calls', 'map': 'map', 'listen': 'listen', 'aviation': 'aviation',
               'dashboard': 'dashboard', 'cameras': 'cameras', 'history': 'history', 'settings': 'settings' };
  var inApp = false;
  try { inApp = window.parent !== window && /\/app$/.test(window.parent.location.pathname); } catch (e) { /* not ours */ }
  if (!inApp) return;
  document.documentElement.classList.add('in-app');
  var dir = location.pathname.replace(/[^/]*$/, '');
  function tabOf(a) {
    if (!a.href || a.target === '_blank' || a.hasAttribute('download')) return null;
    var url = new URL(a.href, location.href);
    if (url.origin !== location.origin || url.pathname.indexOf(dir) !== 0) return null;
    var name = url.pathname.slice(dir.length);
    return Object.prototype.hasOwnProperty.call(TABS, name) ? TABS[name] : null;
  }
  function tell(msg) { msg.app = true; window.parent.postMessage(msg, location.origin); }
  // Links to another tab switch tabs instead of opening that page inside this one.
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    var tab = tabOf(a);
    if (!tab) return;
    e.preventDefault();
    tell({ go: tab, url: a.href });
  }, true);
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('header a[href]').forEach(function (a) { if (tabOf(a)) a.classList.add('app-tab-link'); });
    var opener = document.getElementById('recaps-open');
    var panel = document.getElementById('recaps');
    if (opener) opener.classList.add('app-tab-link');
    if (panel) {
      // The map's 12-hour summaries panel is the app's Summaries tab.
      new MutationObserver(function () { tell({ recaps: !panel.hidden }); })
        .observe(panel, { attributes: true, attributeFilter: ['hidden'] });
    }
    var own = location.pathname.slice(dir.length);
    // The map's Incidents / Map / Live calls switcher: the app's bottom tabs drive it on a phone.
    if (typeof window.pick === 'function') {
      var pick = window.pick;
      window.pick = function (pane) { pick(pane); tell({ pane: pane }); };
    }
    tell({ ready: true, page: Object.prototype.hasOwnProperty.call(TABS, own) ? TABS[own] : '' });
  });
  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin || !e.data || !e.data.app) return;
    var panel = document.getElementById('recaps');
    if (e.data.recaps === true && panel && panel.hidden && typeof window.openRecaps === 'function') window.openRecaps();
    if (e.data.recaps === false && panel) panel.hidden = true;
    if (e.data.pane && typeof window.pick === 'function') window.pick(e.data.pane);
  });
})();
