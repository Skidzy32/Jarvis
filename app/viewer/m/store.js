/*
 * Jarvis Mobile -- the phone's own storage and the sync to the PC.
 *
 * What you capture is written to this phone's IndexedDB FIRST, and only then
 * sent to Jarvis on the PC. An entry is marked "synced" only after the PC says,
 * for that exact entry and revision, that it is saved (or was already there).
 * Every entry has a stable id made here, so sending it twice is harmless: the
 * PC answers "duplicate" and keeps one copy.
 *
 * Not encrypted: IndexedDB is ordinary browser storage. Anyone with this phone
 * unlocked and this browser open can read it, and clearing site data, the
 * browser evicting storage, losing the phone or uninstalling the app deletes
 * anything not yet synced. Sent entries' text is removed from the phone after
 * KEEP_SENT_DAYS.
 *
 * Works in the browser (window.JarvisStore) and in Node for tests (module.exports),
 * where an in-memory store and a fake fetch are passed in.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.JarvisStore = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var TYPES = ["note", "diary", "idea", "task", "reminder", "project", "capture"];
  var BATCH = 50;
  var KEEP_SENT_DAYS = 7;
  var BACKOFF = [5000, 15000, 60000, 180000, 300000];

  function uuid() {
    var c = (typeof crypto !== "undefined") ? crypto : null;
    if (c && c.randomUUID) return c.randomUUID();
    var b = new Uint8Array(16);
    if (c && c.getRandomValues) c.getRandomValues(b);
    else for (var i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
    var h = Array.prototype.map.call(b, function (x) { return (x + 256).toString(16).slice(1); }).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }

  function nowIso() {
    // local time with its offset, so the PC files it under the day you wrote it
    var d = new Date(), off = -d.getTimezoneOffset(), s = off >= 0 ? "+" : "-", a = Math.abs(off);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + "T" + p(d.getHours()) + ":" +
      p(d.getMinutes()) + ":" + p(d.getSeconds()) + s + p(Math.floor(a / 60)) + ":" + p(a % 60);
  }

  // ---- storage backends ----------------------------------------------------------------
  function memoryBackend() {
    var entries = {}, meta = {};
    function clone(x) { return x === undefined ? undefined : JSON.parse(JSON.stringify(x)); }
    return {
      all: function () { return Promise.resolve(Object.keys(entries).map(function (k) { return clone(entries[k]); })); },
      get: function (id) { return Promise.resolve(clone(entries[id])); },
      put: function (e) { entries[e.id] = clone(e); return Promise.resolve(); },
      del: function (id) { delete entries[id]; return Promise.resolve(); },
      getMeta: function (k) { return Promise.resolve(clone(meta[k])); },
      setMeta: function (k, v) { meta[k] = clone(v); return Promise.resolve(); }
    };
  }

  function idbBackend(name) {
    var dbp = new Promise(function (resolve, reject) {
      var r = indexedDB.open(name || "jarvis-mobile", 1);
      r.onupgradeneeded = function () {
        var db = r.result;
        if (!db.objectStoreNames.contains("entries")) db.createObjectStore("entries", { keyPath: "id" });
        if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta", { keyPath: "key" });
      };
      r.onsuccess = function () { resolve(r.result); };
      r.onerror = function () { reject(r.error); };
    });
    function tx(store, mode, fn) {
      return dbp.then(function (db) {
        return new Promise(function (resolve, reject) {
          var t = db.transaction(store, mode), s = t.objectStore(store), out;
          var req = fn(s);
          if (req) req.onsuccess = function () { out = req.result; };
          t.oncomplete = function () { resolve(out); };     // resolved only once it is really written
          t.onerror = t.onabort = function () { reject(t.error || new Error("storage failed")); };
        });
      });
    }
    return {
      all: function () { return tx("entries", "readonly", function (s) { return s.getAll(); }); },
      get: function (id) { return tx("entries", "readonly", function (s) { return s.get(id); }); },
      put: function (e) { return tx("entries", "readwrite", function (s) { return s.put(e); }); },
      del: function (id) { return tx("entries", "readwrite", function (s) { return s.delete(id); }); },
      getMeta: function (k) {
        return tx("meta", "readonly", function (s) { return s.get(k); }).then(function (r) { return r ? r.value : undefined; });
      },
      setMeta: function (k, v) { return tx("meta", "readwrite", function (s) { return s.put({ key: k, value: v }); }); }
    };
  }

  // ---- the store -------------------------------------------------------------------------
  function create(opts) {
    opts = opts || {};
    var db = opts.backend || idbBackend(opts.name);
    var fetchFn = opts.fetch || (typeof fetch !== "undefined" ? fetch.bind(self) : null);
    var base = opts.base || "";
    var listeners = [];
    var syncing = null, retryTimer = null, failures = 0;
    var state = { connection: "unknown", lastSync: null, lastError: null, signedIn: null };

    function emit() { listeners.forEach(function (f) { try { f(state); } catch (e) { /* a listener's problem */ } }); }
    function setState(k) { for (var key in k) state[key] = k[key]; emit(); }

    function add(fields) {
      if (TYPES.indexOf(fields.type) < 0) return Promise.reject(new Error("unknown type"));
      var text = String(fields.text || "").trim();
      if (!text) return Promise.reject(new Error("Nothing to save."));
      var t = nowIso();
      var e = { id: uuid(), rev: 1, type: fields.type, text: text, created: t, updated: t,
                due: fields.due || null, project_id: fields.project_id || null, project_title: fields.project_title || null,
                allow_cloud: fields.allow_cloud === true, status: "pending", attempts: 0, last_error: null,
                synced_at: null, record_id: null };
      return db.put(e).then(function () { return e; });
    }

    function edit(id, fields) {
      return db.get(id).then(function (e) {
        if (!e) throw new Error("That entry isn't on this phone any more.");
        if (e.status === "synced") throw new Error("It's already in Jarvis on the PC; edit it there.");
        if (e.status === "syncing") throw new Error("It's being sent right now; try again in a moment.");
        ["type", "text", "due", "project_id", "project_title", "allow_cloud"].forEach(function (k) {
          if (k in fields) e[k] = k === "text" ? String(fields[k]).trim() : fields[k];
        });
        if (!e.text) throw new Error("Nothing to save.");
        e.rev += 1; e.updated = nowIso(); e.status = "pending"; e.last_error = null;
        return db.put(e).then(function () { return e; });
      });
    }

    function remove(id) {
      return db.get(id).then(function (e) {
        if (e && e.status === "syncing") throw new Error("It's being sent right now; try again in a moment.");
        return db.del(id);
      });
    }

    function list() {
      return db.all().then(function (all) {
        return (all || []).sort(function (a, b) { return a.created < b.created ? 1 : -1; });
      });
    }

    function counts() {
      return list().then(function (all) {
        var c = { pending: 0, failed: 0, synced: 0, syncing: 0 };
        all.forEach(function (e) { c[e.status] = (c[e.status] || 0) + 1; });
        c.waiting = c.pending + c.failed + c.syncing;
        return c;
      });
    }

    function payload(e) {
      return { id: e.id, rev: e.rev, type: e.type, text: e.text, created: e.created, due: e.due,
               project_id: e.project_id, allow_cloud: e.allow_cloud };
    }

    function request(path, body, timeoutMs) {
      if (!fetchFn) return Promise.reject(new Error("no network"));
      var ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
      var timer = ctl ? setTimeout(function () { ctl.abort(); }, timeoutMs || 20000) : null;
      var init = { method: body ? "POST" : "GET", credentials: "same-origin", cache: "no-store",
                   headers: body ? { "Content-Type": "application/json", "X-Jarvis-Request": "1" } : {} };
      if (body) init.body = JSON.stringify(body);
      if (ctl) init.signal = ctl.signal;
      return fetchFn(base + path, init).then(function (r) {
        if (timer) clearTimeout(timer);
        return r;
      }, function (err) {
        if (timer) clearTimeout(timer);
        throw err;
      });
    }

    function ping() {
      return request("/mobile/session", null, 8000).then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }).then(function (j) {
        setState({ connection: j.signed_in ? "online" : "signed_out", signedIn: !!j.signed_in, device: j.device || null });
        return j;
      }, function (err) {
        setState({ connection: "offline" });
        throw err;
      });
    }

    function scheduleRetry() {
      if (retryTimer) return;
      var wait = BACKOFF[Math.min(failures, BACKOFF.length - 1)];
      failures += 1;
      retryTimer = setTimeout(function () { retryTimer = null; sync(); }, wait);
      setState({ nextRetry: Date.now() + wait });
    }

    function sync() {
      if (syncing) return syncing;                          // one at a time
      setState({ syncing: true });
      syncing = runSync().then(function (r) { syncing = null; setState({ syncing: false }); return r; },
                               function (e) { syncing = null; setState({ syncing: false }); throw e; });
      return syncing;
    }

    function runSync() {
      var report = { sent: 0, confirmed: 0, failed: 0, stoppedBy: null };
      return list().then(function (all) {
        var todo = all.filter(function (e) { return e.status === "pending" || e.status === "failed" || e.status === "syncing"; })
                      .sort(function (a, b) { return a.created < b.created ? -1 : 1; });
        if (!todo.length) return prune().then(function () { failures = 0; setState({ lastError: null }); return report; });
        var batches = [];
        for (var i = 0; i < todo.length; i += BATCH) batches.push(todo.slice(i, i + BATCH));
        var chain = Promise.resolve();
        batches.forEach(function (batch) {
          chain = chain.then(function () {
            if (report.stoppedBy) return;
            return sendBatch(batch, report);
          });
        });
        return chain.then(function () { return prune(); }).then(function () {
          if (report.stoppedBy === "offline" || report.stoppedBy === "server") scheduleRetry();
          else if (!report.stoppedBy) { failures = 0; setState({ lastSync: new Date().toISOString(), lastError: null, nextRetry: null }); }
          return report;
        });
      });
    }

    function sendBatch(batch, report) {
      var sentRevs = {};
      return Promise.all(batch.map(function (e) {
        sentRevs[e.id] = e.rev;
        e.status = "syncing"; e.attempts = (e.attempts || 0) + 1; e.last_attempt = new Date().toISOString();
        return db.put(e);
      })).then(function () {
        report.sent += batch.length;
        return request("/mobile/sync", { entries: batch.map(payload) }, 30000);
      }).then(function (r) {
        if (r.status === 401) { report.stoppedBy = "signed_out"; setState({ connection: "signed_out", signedIn: false }); return null; }
        if (!r.ok) { report.stoppedBy = "server"; throw new Error("Jarvis answered HTTP " + r.status); }
        return r.json();
      }).then(function (j) {
        if (!j) return back(batch, "Signed out: pair this phone again to send it.");
        if (!j.ok) { report.stoppedBy = "server"; return back(batch, j.error || "Jarvis couldn't take them."); }
        setState({ connection: "online", signedIn: true });
        var byId = {};
        (j.results || []).forEach(function (x) { byId[x.id] = x; });
        return Promise.all(batch.map(function (e) {
          return db.get(e.id).then(function (cur) {
            if (!cur) return;
            var x = byId[e.id];
            var ok = x && (x.status === "saved" || x.status === "duplicate" || x.status === "saved_new_version");
            if (ok && x.rev === cur.rev && sentRevs[e.id] === cur.rev) {
              cur.status = "synced"; cur.synced_at = new Date().toISOString(); cur.record_id = x.record_id;
              cur.server_title = x.title || null; cur.last_error = null;
              report.confirmed += 1;
            } else if (ok) {
              cur.status = "pending";                      // edited while it was on its way: send the new version
            } else {
              cur.status = "failed"; cur.last_error = (x && x.error) || "Jarvis didn't confirm this one.";
              report.failed += 1;
            }
            return db.put(cur);
          });
        }));
      }).catch(function (err) {
        if (!report.stoppedBy) report.stoppedBy = "offline";
        setState({ connection: report.stoppedBy === "offline" ? "offline" : state.connection,
                   lastError: String(err && err.message || err) });
        return back(batch, report.stoppedBy === "offline" ? "Couldn't reach Jarvis; will try again." : String(err.message || err));
      });
    }

    function back(batch, why) {
      // nothing confirmed: everything in the batch stays on the phone, ready for another try
      return Promise.all(batch.map(function (e) {
        return db.get(e.id).then(function (cur) {
          if (cur && cur.status === "syncing") { cur.status = "pending"; cur.last_error = why; return db.put(cur); }
        });
      }));
    }

    function prune() {
      var cutoff = Date.now() - KEEP_SENT_DAYS * 864e5;
      return db.all().then(function (all) {
        return Promise.all((all || []).filter(function (e) {
          return e.status === "synced" && e.synced_at && Date.parse(e.synced_at) < cutoff;
        }).map(function (e) { return db.del(e.id); }));
      });
    }

    function exportText() {
      // everything not yet confirmed by the PC, as plain text you can paste or keep as a file
      // (browser storage can be cleared; this is the escape hatch). Nothing is changed or removed.
      return list().then(function (all) {
        var w = all.filter(function (e) { return e.status !== "synced"; })
                   .sort(function (a, b) { return a.created < b.created ? -1 : 1; });
        var lines = ["Jarvis Mobile: " + w.length + " entr" + (w.length === 1 ? "y" : "ies") +
                     " not yet saved to Jarvis (exported " + nowIso() + ")", ""];
        w.forEach(function (e) {
          var head = "[" + e.type + "] " + e.created;
          if (e.due) head += " · due " + e.due;
          if (e.project_title) head += " · project " + e.project_title;
          lines.push(head, e.text, "id " + e.id + " rev " + e.rev, "");
        });
        return { count: w.length, text: lines.join("\n"),
                 json: JSON.stringify({ exported: nowIso(), entries: w.map(payload) }, null, 2) };
      });
    }

    function recover() {
      // an app closed mid-sync leaves "syncing" marks: they mean "not confirmed", so pending again
      return db.all().then(function (all) {
        return Promise.all((all || []).filter(function (e) { return e.status === "syncing"; }).map(function (e) {
          e.status = "pending"; return db.put(e);
        }));
      });
    }

    return {
      add: add, edit: edit, remove: remove, list: list, counts: counts, sync: sync, ping: ping, recover: recover,
      exportText: exportText,
      request: request, state: state, getMeta: function (k) { return db.getMeta(k); },
      setMeta: function (k, v) { return db.setMeta(k, v); },
      onChange: function (f) { listeners.push(f); },
      _resetBackoff: function () { failures = 0; if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; } }
    };
  }

  return { create: create, memoryBackend: memoryBackend, TYPES: TYPES, uuid: uuid, nowIso: nowIso, KEEP_SENT_DAYS: KEEP_SENT_DAYS };
});
