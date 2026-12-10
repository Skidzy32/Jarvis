/* Jarvis Mobile service worker.
 * Keeps ONLY the app itself (these files) so it opens with no connection.
 * Nothing else is cached: chat replies, notes, memories, tasks and every other
 * request go straight to the network (or fail), never into this cache.
 *
 * Updates (2026-10-21): the app opens from the cache at once, and the whole app
 * is then fetched again as ONE set -- when it opens, and whenever the page asks
 * (it does when brought back to the screen: iPhone resumes a Home Screen app
 * without reloading it). Only if a file really changed is the complete new set
 * stored, together, and the page told, so it can reload into it. Old and new
 * files are never mixed in the cache. */
"use strict";
var CACHE = "jarvis-shell-stage4-4";
var SHELL = ["./", "index.html", "app.css", "app.js", "store.js", "manifest.webmanifest",
             "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"];
var SHELL_URLS = SHELL.map(function (p) { return new URL(p, self.registration.scope).href; });

self.addEventListener("install", function (ev) {
  ev.waitUntil(caches.open(CACHE).then(function (c) {
    return c.addAll(SHELL.map(function (p) { return new Request(p, { cache: "no-cache" }); }));
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (ev) {
  ev.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k.indexOf("jarvis-shell-") === 0 && k !== CACHE; })
                           .map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));   // open pages switch over (they reload, app.js)
});

function sameBytes(a, b) {
  if (!a || !b || a.byteLength !== b.byteLength) return false;
  var x = new Uint8Array(a), y = new Uint8Array(b);
  for (var i = 0; i < x.length; i++) if (x[i] !== y[i]) return false;
  return true;
}

function tellPages(msg) {
  return self.clients.matchAll({ type: "window" }).then(function (cs) {
    cs.forEach(function (c) { c.postMessage(msg); });
  });
}

// Fetch every app file; if any differs from the cached copy, store them all and tell the pages.
// Any failure (offline, PC asleep) leaves the cache exactly as it was.
var refreshing = null;
function refreshShell() {
  if (refreshing) return refreshing;
  refreshing = caches.open(CACHE).then(function (c) {
    return Promise.all(SHELL_URLS.map(function (u) {
      return fetch(u, { cache: "no-cache", credentials: "same-origin" }).then(function (r) {
        if (!r || !r.ok) throw new Error("not ok");
        return Promise.all([r.clone().arrayBuffer(), c.match(u).then(function (old) { return old ? old.arrayBuffer() : null; })])
          .then(function (b) { return { url: u, resp: r, changed: !sameBytes(b[0], b[1]) }; });
      });
    })).then(function (all) {
      if (!all.some(function (x) { return x.changed; })) return false;
      return Promise.all(all.map(function (x) { return c.put(x.url, x.resp); })).then(function () { return true; });
    });
  }).then(function (changed) {
    refreshing = null;
    return changed ? tellPages({ type: "jarvis-app-updated", cache: CACHE }).then(function () { return true; }) : false;
  }, function () { refreshing = null; return false; });
  return refreshing;
}

self.addEventListener("message", function (ev) {
  if (ev.data && ev.data.type === "jarvis-check-update") ev.waitUntil(refreshShell());
});

self.addEventListener("fetch", function (ev) {
  var req = ev.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  url.search = ""; url.hash = "";
  var key = url.href;
  var nav = req.mode === "navigate" && key.indexOf(self.registration.scope) === 0;
  if (nav) key = new URL("index.html", self.registration.scope).href;
  if (SHELL_URLS.indexOf(key) < 0) return;          // not part of the app: the network, uncached
  // the app opens at once from the cache (an unreachable PC can take a long time to fail);
  // opening it also checks the whole app for a newer version (refreshShell)
  ev.respondWith(caches.open(CACHE).then(function (c) {
    return c.match(key).then(function (hit) {
      if (hit) {
        if (nav) ev.waitUntil(refreshShell());
        return hit;
      }
      return fetch(key, { cache: "no-cache", credentials: "same-origin" }).then(function (r) {
        if (r && r.ok) c.put(key, r.clone());
        return r;
      }).catch(function () { return new Response("Jarvis is offline and the app isn't saved yet.", { status: 503 }); });
    });
  }));
});
