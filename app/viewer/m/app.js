/* Jarvis Mobile: the phone app. Talks to the same Jarvis on your PC
 * through its phone listener; captures are saved on the phone first (store.js). */
(function () {
  "use strict";
  var VERSION = "stage4-4";
  var $ = function (id) { return document.getElementById(id); };
  var store = JarvisStore.create();
  var TYPE_LABELS = { note: "Note", diary: "Diary", idea: "Idea", task: "Task", reminder: "Reminder",
                      project: "Project", capture: "Quick" };
  var ui = { view: null, type: "note", mode: null, convId: null, pendingMsg: null, busy: false,
             notesSub: "memories", skippedPair: false };

  // ---- small helpers ------------------------------------------------------------------
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    for (var k in (attrs || {})) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "cls") n.className = attrs[k];
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), attrs[k]);
      else n.setAttribute(k, attrs[k]);
    }
    (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function say(id, text, kind) { var n = $(id); n.textContent = text || ""; n.className = "msg" + (kind ? " " + kind : ""); }
  function when(iso) {
    if (!iso) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) {          // a date with no time (older requests imported from notes)
      var p = iso.split("-");
      return new Date(+p[0], p[1] - 1, +p[2]).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
    }
    var d = new Date(iso);
    if (isNaN(d)) return String(iso).slice(0, 16);
    var today = new Date(); var same = d.toDateString() === today.toDateString();
    return same ? "today " + d.toTimeString().slice(0, 5)
                : d.toLocaleDateString(undefined, { day: "numeric", month: "short" }) + " " + d.toTimeString().slice(0, 5);
  }
  function api(path, body, timeoutMs) {
    return store.request(path, body, timeoutMs).then(function (r) {
      if (r.status === 401) { setConn("signed_out"); var e = new Error("signed_out"); e.signedOut = true; throw e; }
      if (!r.ok) throw new Error("Jarvis answered HTTP " + r.status);
      return r.json();
    });
  }

  // ---- connection pill --------------------------------------------------------------------
  function setConn(c) {
    store.state.connection = c;
    renderConn();
  }
  function renderConn() {
    store.counts().then(function (c) {
      var s = store.state.connection, n = c.waiting;
      var b = $("conn");
      b.className = "conn " + s;
      b.textContent = s === "online" ? (store.state.syncing && n ? "Synchronising " + n + "…"
                                         : n ? "Connected · " + n + " awaiting sync" : "Connected to Jarvis")
        : s === "offline" ? "PC not reachable" + (n ? " · " + n + " on this iPhone" : "")
        : s === "signed_out" ? "Not signed in" + (n ? " · " + n + " waiting" : "") : "Checking…";
      $("wait-count").textContent = n;
      var badge = $("more-badge");
      badge.hidden = !n; badge.textContent = n;
      $("phone-warning").hidden = !n;
      $("export-row").hidden = !n;
    });
  }
  var wasSyncing = false;
  store.onChange(function (st) {
    renderConn();
    // any sync that just finished (a button, a retry timer, coming back online): show the new statuses
    if (wasSyncing && !st.syncing && !ui.editing) {
      if (ui.view === "capture") renderEntries();
      if (ui.view === "tasks") renderTasks();
    }
    wasSyncing = !!st.syncing;
  });

  function check() {
    return store.ping().then(function (j) {
      if (j.signed_in) {
        store.sync().then(afterSync, afterSync);
        flushImprovements().then(function () { if (ui.view === "improve") renderImprove(); });
        if (ui.view === "chat") openChat();
        if (ui.view === "settings") renderSettings();
      }
      else if (!ui.skippedPair) show("pair");
      return j;
    }, function () {
      renderConn(); if (ui.view === "chat") openChat();
      if (ui.view === "improve") renderImprove();
      if (ui.view === "settings") renderSettings();
      return null;
    });
  }
  function afterSync() { renderConn(); if (ui.view === "capture") renderEntries(); if (ui.view === "more") renderMore(); }

  // ---- navigation ------------------------------------------------------------------------------
  function show(view) {
    if (view !== ui.view && view !== "improve" && view !== "settings") ui.back = view;   // where Back returns to
    ui.view = view;
    ["pair", "capture", "chat", "tasks", "notes", "more", "improve", "settings"].forEach(function (v) { $("v-" + v).hidden = v !== view; });
    var tab = view === "improve" ? "tasks" : view;
    Array.prototype.forEach.call(document.querySelectorAll(".tabs button"), function (b) {
      if (b.dataset.view === tab) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    if (view === "improve") renderImprove();
    if (view === "settings") renderSettings();
    window.scrollTo(0, 0);
    document.querySelector(".tabs").hidden = view === "pair";
    if (view === "capture") renderEntries();
    if (view === "chat") openChat();
    if (view === "tasks") renderTasks();
    if (view === "notes") renderNotes();
    if (view === "more") renderMore();
    try { localStorage.setItem("jarvis.view", view === "pair" ? "capture" : view); } catch (e) { /* private mode */ }
  }
  Array.prototype.forEach.call(document.querySelectorAll(".tabs button"), function (b) {
    b.addEventListener("click", function () { show(b.dataset.view); });
  });
  $("conn").addEventListener("click", function () { check(); show("more"); });

  // ---- pairing ---------------------------------------------------------------------------------
  $("pair-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    say("pair-msg", "Pairing…");
    api("/mobile/pair", { code: $("pair-code").value, name: $("pair-name").value || "My phone" }).then(function (j) {
      if (!j.ok) { say("pair-msg", j.error, "err"); return; }
      say("pair-msg", "Paired as " + j.device.name + ".", "ok");
      $("pair-code").value = "";
      store._resetBackoff();
      check().then(function () { show("capture"); });
    }, function (e) { say("pair-msg", e.signedOut ? "Not accepted." : "Couldn't reach Jarvis: " + e.message, "err"); });
  });
  $("pair-skip").addEventListener("click", function () { ui.skippedPair = true; show("capture"); });

  // ---- capture -----------------------------------------------------------------------------------
  var typesBox = $("types");
  Object.keys(TYPE_LABELS).forEach(function (t) {
    typesBox.appendChild(el("button", { type: "button", cls: "chip", role: "radio", "data-type": t, text: TYPE_LABELS[t],
      onclick: function () { pickType(t); } }));
  });
  function pickType(t) {
    ui.type = t;
    Array.prototype.forEach.call(typesBox.children, function (b) { b.setAttribute("aria-checked", b.dataset.type === t); });
    $("cap-due-row").hidden = !(t === "task" || t === "reminder");
    $("cap-proj-row").hidden = !(t === "project" || t === "task");
    $("cap-text").placeholder = { diary: "How was today?", task: "What needs doing?", reminder: "Remind me to…",
      idea: "An idea…", project: "A note for a project…" }[t] || "What's on your mind?";
  }
  pickType("note");

  function loadProjects() {
    store.getMeta("projects").then(function (list) {
      var sel = $("cap-proj"), keep = sel.value;
      clear(sel); sel.appendChild(el("option", { value: "", text: "(none)" }));
      (list || []).forEach(function (p) { sel.appendChild(el("option", { value: p.id, text: p.title })); });
      sel.value = keep;
    });
  }

  $("cap-save").addEventListener("click", function () {
    var sel = $("cap-proj"), pid = $("cap-proj-row").hidden ? "" : sel.value;
    store.add({ type: ui.type, text: $("cap-text").value, due: $("cap-due-row").hidden ? null : ($("cap-due").value || null),
                project_id: pid || null, project_title: pid ? sel.options[sel.selectedIndex].text : null,
                allow_cloud: false }).then(function () {   // phone captures never go to a cloud AI
      $("cap-text").value = ""; $("cap-due").value = "";
      say("cap-msg", "Saved on this iPhone.", "ok");
      askPersist();
      renderEntries(); renderConn();
      if (store.state.connection === "online") store.sync().then(function (r) {
        afterSync();
        if (r && r.confirmed) say("cap-msg", "Saved to Jarvis ✓", "ok");
      }, afterSync);
    }, function (e) { say("cap-msg", e.message, "err"); });
  });

  function askPersist() {
    if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(function () {});
  }

  function entryItem(e) {
    // Saved on this iPhone -> Awaiting sync -> Synchronising -> Saved to Jarvis (or Sync failed).
    // "Saved to Jarvis" only ever follows the PC confirming this exact entry and revision (store.js).
    var status = e.status === "synced" ? el("span", { cls: "pill pc", text: "Saved to Jarvis ✓" })
      : e.status === "failed" ? el("span", { cls: "pill fail", text: "Sync failed" })
      : e.status === "syncing" ? el("span", { cls: "pill phone", text: "Synchronising…" })
      : e.attempts ? el("span", { cls: "pill phone", text: "Awaiting sync" })
      : el("span", { cls: "pill phone", text: "Saved on this iPhone" });
    var meta = el("div", { cls: "meta" }, [status, el("span", { text: TYPE_LABELS[e.type] }),
      el("span", { text: "written " + when(e.created) })]);
    if (e.due) meta.appendChild(el("span", { text: "due " + e.due }));
    if (e.project_title) meta.appendChild(el("span", { text: e.project_title }));
    if (!e.allow_cloud) meta.appendChild(el("span", { cls: "pill priv", text: "private" }));
    var li = el("li", {}, [el("div", { text: e.text.length > 240 ? e.text.slice(0, 240) + "…" : e.text }), meta]);
    if (e.last_error && e.status !== "synced") li.appendChild(el("div", { cls: "small warn", text: e.last_error }));
    if (e.status === "pending" || e.status === "failed") {
      li.appendChild(el("div", { cls: "acts" }, [
        el("button", { type: "button", text: "Edit", onclick: function () { editEntry(e, li); } }),
        el("button", { type: "button", text: "Delete", onclick: function () {
          if (confirm("Delete this from the phone? It hasn't reached your PC, so it will be gone.")) {
            store.remove(e.id).then(renderEntries, function (err) { alert(err.message); });
          } } })]));
    }
    return li;
  }

  function editEntry(e, li) {
    var ta = el("textarea", { rows: "5" }); ta.value = e.text;
    var box = el("div", {}, [ta, el("div", { cls: "acts" }, [
      el("button", { type: "button", cls: "primary", text: "Save changes", onclick: function () {
        store.edit(e.id, { text: ta.value }).then(function () { renderEntries(); if (store.state.connection === "online") store.sync().then(afterSync, afterSync); },
          function (err) { alert(err.message); renderEntries(); });
      } }),
      el("button", { type: "button", text: "Cancel", onclick: renderEntries })])]);
    ui.editing = true;
    clear(li); li.appendChild(box); ta.focus();
  }

  function renderEntries() {
    ui.editing = false;
    loadProjects();
    store.list().then(function (all) {
      var pend = $("pending"), sent = $("sent");
      clear(pend); clear(sent);
      var w = all.filter(function (e) { return e.status !== "synced"; });
      var s = all.filter(function (e) { return e.status === "synced"; }).slice(0, 15);
      w.forEach(function (e) { pend.appendChild(entryItem(e)); });
      s.forEach(function (e) { sent.appendChild(entryItem(e)); });
      if (!w.length) pend.appendChild(el("li", { cls: "muted", text: "Nothing waiting. Everything you captured has reached your PC." }));
      if (!s.length) sent.appendChild(el("li", { cls: "muted", text: "Nothing sent in the last " + JarvisStore.KEEP_SENT_DAYS + " days." }));
    });
  }

  // ---- chat --------------------------------------------------------------------------------------------
  function bubble(kind, text, extra) {
    var b = el("div", { cls: "bubble " + kind }, [text]);
    if (extra) b.appendChild(extra);
    $("chat-log").appendChild(b);
    b.scrollIntoView({ block: "end" });
    return b;
  }
  function setMode(m) {
    ui.mode = m;
    Array.prototype.forEach.call(document.querySelectorAll(".chatbar .seg button"), function (b) {
      b.setAttribute("aria-checked", b.dataset.mode === m);
    });
    $("chat-mode-note").textContent = m === "local"
      ? "Answered by the model on your PC. Never sent to a cloud AI; saved privately on your PC."
      : "Answered by a cloud AI (OpenRouter). Your private local chats aren't sent to it.";
    $("chat-list").hidden = m !== "local";
  }
  function openChat() {
    if (store.state.connection !== "online") {
      clear($("chat-log"));
      var s = store.state.connection;
      bubble("sys", s === "signed_out" ? "Pair this phone to chat (Sync › or the banner)."
        : s === "offline" ? "Chat needs your PC, which can't be reached just now. Capture still works; it will sync later."
        : "Connecting to your PC…").setAttribute("data-offline", "1");
      $("chat-send").disabled = true;
      return;
    }
    // connected now: drop the "not connected" note from before
    Array.prototype.forEach.call(document.querySelectorAll("#chat-log [data-offline]"), function (n) { n.remove(); });
    $("chat-send").disabled = false;
    api("/chat/mode").then(function (j) {
      setMode(j.mode);
      var c = j.mode === "local" ? j.conversation : null;      // the saved local conversation belongs to Local only
      $("chat-title").textContent = c ? "“" + c.title + "”" : "";
      if (c && c.id !== ui.convId) { ui.convId = c.id; loadConversation(c.id); }
      else if (!c && j.mode !== "local" && ui.convId) { ui.convId = null; clear($("chat-log")); }
      if (!c && !$("chat-log").children.length) bubble("sys", j.mode === "local" ? "Start a conversation. It stays on your PC."
                                                                     : "Cloud chat. Pick Local (PC) to keep a conversation on your PC.");
    }, chatFail);
  }
  function loadConversation(id) {
    clear($("chat-log"));
    api("/local/conversation?id=" + encodeURIComponent(id)).then(function (j) {
      if (!j.ok) return;
      (j.conversation.items || []).slice(-30).forEach(function (m) {
        bubble(m.role === "user" ? "me" : "jarvis", m.content);
      });
    }, chatFail);
  }
  Array.prototype.forEach.call(document.querySelectorAll(".chatbar .seg button"), function (b) {
    b.addEventListener("click", function () {
      var m = b.dataset.mode;
      api("/chat/mode", { mode: m }).then(function (j) {
        setMode(j.mode);
        clear($("chat-log")); ui.convId = null;
        bubble("sys", j.spoken || (m === "local" ? "Local mode." : "Cloud mode."));
        if (j.conversation && j.mode === "local") { ui.convId = j.conversation.id; $("chat-title").textContent = "“" + j.conversation.title + "”"; loadConversation(j.conversation.id); }
        else $("chat-title").textContent = "";
      }, chatFail);
    });
  });
  $("chat-new").addEventListener("click", function () {
    var path = ui.mode === "local" ? "/local/conversation/new" : "/session/new";
    api(path, {}).then(function (j) {
      clear($("chat-log")); ui.convId = null; $("chat-title").textContent = "";
      bubble("sys", j.spoken || "A fresh page.");
    }, chatFail);
  });
  $("chat-list").addEventListener("click", function () { $("chat-convs").hidden = false; listConvs(""); });
  $("conv-close").addEventListener("click", function () { $("chat-convs").hidden = true; });
  var convTimer = null;
  $("conv-q").addEventListener("input", function () {
    clearTimeout(convTimer); var q = this.value; convTimer = setTimeout(function () { listConvs(q); }, 300);
  });
  function listConvs(q) {
    api("/local/conversations" + (q ? "?q=" + encodeURIComponent(q) : "")).then(function (j) {
      var ul = $("conv-list"); clear(ul);
      (j.conversations || []).forEach(function (c) {
        ul.appendChild(el("li", { cls: "tap", onclick: function () {
          api("/local/conversation/open", { id: c.id }).then(function (r) {
            if (!r.ok) { alert(r.error); return; }
            $("chat-convs").hidden = true; setMode("local"); ui.convId = c.id;
            $("chat-title").textContent = "“" + r.conversation.title + "”";
            clear($("chat-log"));
            (r.conversation.items || []).slice(-30).forEach(function (m) { bubble(m.role === "user" ? "me" : "jarvis", m.content); });
          }, chatFail);
        } }, [el("div", { text: c.title }), el("div", { cls: "meta", text: when(c.updated) + " · " + (c.messages || 0) + " messages" })]));
      });
      if (!ul.children.length) ul.appendChild(el("li", { cls: "muted", text: q ? "Nothing matches." : "No saved local conversations yet." }));
    }, chatFail);
  }
  function chatFail(e) {
    if (e && e.signedOut) { bubble("err", "This phone isn't signed in any more. Pair it again (Sync tab)."); return; }
    setConn("offline");
    bubble("err", "Couldn't reach Jarvis on your PC.");
  }

  var ta = $("chat-text");
  ta.addEventListener("input", function () { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 240) + "px"; });
  $("chat-form").addEventListener("submit", function (ev) { ev.preventDefault(); send(ta.value); });

  function send(text, isRetry) {
    text = String(text || "").trim();
    if (!text || ui.busy) return;
    ui.busy = true; ui.pendingMsg = text;
    $("chat-send").disabled = true;
    if (!isRetry) bubble("me", text);
    ta.value = ""; ta.style.height = "auto";
    var started = Date.now(), mode = ui.mode;
    var wait = bubble("sys", mode === "local" ? "Thinking on your PC…" : "Asking the cloud AI…");
    var tick = setInterval(function () {
      var s = Math.round((Date.now() - started) / 1000);
      wait.textContent = (mode === "local"
        ? (s > 8 ? "Your PC is loading the local model or still thinking (" + s + " s). A first reply after a quiet spell can take ~30 s."
                 : "Thinking on your PC… " + s + " s")
        : "Asking the cloud AI… " + s + " s");
    }, 1000);
    // 2026-10-19 (quality pass, as the desktop page): listing and record questions ("show all
    // notes in X", "what needs fixing?", "what's coming up?") are answered from the stored
    // records on the PC -- complete, no model -- before anything goes to a model.
    askRecords(text, mode).then(function (a) {
      if (!a) return askModel();
      clearInterval(tick); wait.remove();
      bubble("jarvis", a.spoken + (a.text ? "\n\n" + a.text : ""),
             el("span", { cls: "via", text: "from your notes on your PC (no AI)" }));
      ui.pendingMsg = null;
    }).then(function () { ui.busy = false; $("chat-send").disabled = store.state.connection !== "online"; });

    function askModel() {
      return api("/chat", { message: text, mode: mode }, 150000).then(function (j) {
      clearInterval(tick); wait.remove();
      if (j.error || !j.answer) { failed(text, j.error || "No answer came back.", j); return; }
      var via = el("span", { cls: "via", text: j.provider === "local" ? "on your PC · " + (j.model_used || "local model")
                                                    : "cloud · " + (j.model_used || "") });
      if (j.sources && (j.sources.memories.length || j.sources.conversations.length || j.sources.notes.length)) {
        via.textContent += " · looked up on your PC";
      }
      bubble("jarvis", j.answer, via);
      if (j.warning) bubble("sys", j.warning);
      if (j.mode === "local" && ui.mode !== "local") setMode("local");
      if (j.conversation && j.mode === "local") { ui.convId = j.conversation.id; $("chat-title").textContent = "“" + j.conversation.title + "”"; }
      ui.pendingMsg = null;
    }, function (e) {
      clearInterval(tick); wait.remove();
      if (e && e.signedOut) { failed(text, "This phone isn't signed in any more. Pair it again (Sync tab)."); return; }
      var timedOut = e && e.name === "AbortError";
      failed(text, timedOut ? "No reply within 2½ minutes. Your PC may be busy or asleep."
                            : "Couldn't reach Jarvis on your PC (connection lost).", null, true);
      });
    }
  }

  // The records answer, or null to carry on to the model (also when /ask can't be reached:
  // /chat then reports the connection problem as before).
  function askRecords(text, mode) {
    return api("/ask", { question: text, mode: mode }, 20000).then(function (a) {
      return a && a.intent && a.spoken ? a : null;
    }, function () { return null; });
  }

  function failed(text, why, j, network) {
    var extra = el("div", { cls: "acts" }, [
      el("button", { type: "button", text: "Retry", onclick: function () { b.remove(); retry(text, network); } }),
      el("button", { type: "button", text: "Save as a note on the phone", onclick: function () {
        store.add({ type: "note", text: text }).then(function () { b.remove(); bubble("sys", "Saved on the phone; it will reach your PC with the next sync."); renderConn(); });
      } })]);
    var msg = why;
    if (j && j.local_error) msg += "\n(Nothing was sent to a cloud AI.)";
    if (j && j.fallback) msg += "\n\n" + j.fallback;
    var b = bubble("err", msg, extra);
    ta.value = text;                                  // your message is kept
  }

  function retry(text, network) {
    // After a lost connection the PC may have answered already: a local conversation is saved
    // as it goes, so look before asking again (no doubled question).
    if (network && ui.mode === "local" && ui.convId) {
      api("/local/conversation?id=" + encodeURIComponent(ui.convId)).then(function (j) {
        var items = (j.conversation && j.conversation.items) || [];
        var last = items[items.length - 1], prev = items[items.length - 2];
        if (prev && last && prev.role === "user" && prev.content === text && last.role === "assistant") {
          bubble("jarvis", last.content, el("span", { cls: "via", text: "on your PC · (reply recovered after the connection dropped)" }));
          ta.value = ""; return;
        }
        send(text, true);
      }, function () { send(text, true); });
      return;
    }
    send(text, true);
  }

  // ---- tasks --------------------------------------------------------------------------------------------
  function renderTasks() {
    store.list().then(function (all) {
      var mine = all.filter(function (e) { return (e.type === "task" || e.type === "reminder") && e.status !== "synced"; });
      var box = $("tasks-phone"); clear(box);
      if (mine.length) {
        box.appendChild(el("h2", { text: "On this phone, not yet on your PC" }));
        var ul = el("ul", { cls: "list" });
        mine.forEach(function (e) { ul.appendChild(entryItem(e)); });
        box.appendChild(ul);
      }
    });
    var list = $("tasks-list");
    if (store.state.connection !== "online") {
      clear(list); list.appendChild(el("p", { cls: "muted", text: "Your PC can't be reached, so its task list isn't shown. New tasks you capture wait on the phone." }));
      return;
    }
    api("/loops").then(function (j) {
      clear(list);
      var today = new Date().toISOString().slice(0, 10);
      var groups = [["Overdue", function (l) { return l.due && l.due < today; }],
                    ["Today", function (l) { return l.due === today; }],
                    ["Coming up", function (l) { return l.due && l.due > today; }],
                    ["No date", function (l) { return !l.due; }]];
      var loops = j.loops || [];
      groups.forEach(function (g) {
        var items = loops.filter(g[1]);
        if (!items.length) return;
        list.appendChild(el("h2", { text: g[0] + " (" + items.length + ")" }));
        var ul = el("ul", { cls: "list" });
        items.forEach(function (l) { ul.appendChild(loopItem(l)); });
        list.appendChild(ul);
      });
      if (!loops.length) list.appendChild(el("p", { cls: "muted", text: "No open tasks. Splendid." }));
      var pl = $("proj-list"); clear(pl);
      var projects = (j.projects || []).filter(function (p) { return p.status === "active" || p.status === "paused"; });
      store.setMeta("projects", projects.map(function (p) { return { id: p.id, title: p.title }; }));
      projects.forEach(function (p) {
        pl.appendChild(el("li", {}, [el("div", { text: p.title }), el("div", { cls: "meta" }, [
          el("span", { text: p.status }), el("span", { text: p.open_loops + " open" }),
          p.next_action ? el("span", { text: "next: " + p.next_action }) : null, p.target ? el("span", { text: "target " + p.target }) : null])]));
      });
      if (!projects.length) pl.appendChild(el("li", { cls: "muted", text: "No active projects." }));
    }, function (e) { clear(list); list.appendChild(el("p", { cls: "msg err", text: e.signedOut ? "Not signed in." : "Couldn't reach Jarvis." })); });
  }
  function loopItem(l) {
    var li = el("li", {}, [el("div", { text: l.title }), el("div", { cls: "meta" }, [
      el("span", { text: l.kind }), l.due ? el("span", { text: "due " + l.due }) : null])]);
    li.appendChild(el("div", { cls: "acts" }, [
      el("button", { type: "button", text: "Done", onclick: function () {
        api("/loops/update", { record_id: l.id, action: "done" }).then(function (r) {
          if (r.ok) li.classList.add("done"); else alert(r.error);
        }, function () { alert("Couldn't reach Jarvis."); });
      } })]));
    return li;
  }

  // ---- notes & memories -----------------------------------------------------------------------------------
  Array.prototype.forEach.call(document.querySelectorAll("#v-notes .seg button"), function (b) {
    b.addEventListener("click", function () { ui.notesSub = b.dataset.sub; renderNotes(); });
  });
  $("notes-form").addEventListener("submit", function (ev) { ev.preventDefault(); renderNotes(); });
  $("mem-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var t = $("mem-new").value.trim(); if (!t) return;
    api("/local/memories/add", { text: t }).then(function (j) {
      if (!j.ok) { alert(j.error); return; }
      $("mem-new").value = ""; renderNotes();
    }, function () { alert("Couldn't reach Jarvis."); });
  });
  function renderNotes() {
    Array.prototype.forEach.call(document.querySelectorAll("#v-notes .seg button"), function (b) {
      b.setAttribute("aria-selected", b.dataset.sub === ui.notesSub);
    });
    $("mem-form").hidden = ui.notesSub !== "memories";
    $("note-view").hidden = true;
    var ul = $("notes-list"); clear(ul);
    if (store.state.connection !== "online") {
      ul.appendChild(el("li", { cls: "muted", text: "Notes and memories live on your PC, which can't be reached just now." }));
      return;
    }
    var q = $("notes-q").value.trim();
    var ticket = ui.notesTicket = (ui.notesTicket || 0) + 1;   // only the latest search may fill the list
    var fresh = function (fn) { return function (j) { if (ticket === ui.notesTicket) fn(j); }; };
    if (ui.notesSub === "memories") {
      api("/local/memories" + (q ? "?q=" + encodeURIComponent(q) : "")).then(fresh(function (j) {
        (j.memories || []).forEach(function (m) {
          ul.appendChild(el("li", {}, [el("div", { text: m.text }), el("div", { cls: "meta", text: "#" + m.id + " · " + when(m.created) })]));
        });
        if (!ul.children.length) ul.appendChild(el("li", { cls: "muted", text: q ? "No memory matches." : "No saved memories yet." }));
      }), fresh(notesFail));
      return;
    }
    var path = "/mobile/notes?q=" + encodeURIComponent(q) + (ui.notesSub === "inbox" ? "&home=INBOX" : "");
    api(path).then(fresh(function (j) {
      (j.notes || []).forEach(function (n) {
        var meta = el("div", { cls: "meta" }, [el("span", { text: when(n.created) }), el("span", { text: (n.home || "").toLowerCase() })]);
        if (n.local_only) meta.appendChild(el("span", { cls: "pill priv", text: "private" }));
        if (n.phone) meta.appendChild(el("span", { text: "from phone" }));
        ul.appendChild(el("li", { cls: "tap", onclick: function () { openNote(n.id); } }, [el("div", { text: n.title }),
          el("div", { cls: "small muted", text: n.preview }), meta]));
      });
      if (!ul.children.length) ul.appendChild(el("li", { cls: "muted", text: "Nothing found." }));
    }), fresh(notesFail));
  }
  function notesFail(e) { var ul = $("notes-list"); clear(ul); ul.appendChild(el("li", { cls: "msg err", text: e.signedOut ? "Not signed in." : "Couldn't reach Jarvis." })); }
  function openNote(id) {
    api("/mobile/note?id=" + encodeURIComponent(id)).then(function (j) {
      if (!j.ok) { alert(j.error); return; }
      var n = j.note, v = $("note-view"); clear(v);
      v.appendChild(el("div", { cls: "row" }, [el("b", { cls: "grow", text: n.title }),
        el("button", { type: "button", cls: "ghost", text: "Close", onclick: function () { v.hidden = true; } })]));
      v.appendChild(el("pre", { text: n.text }));
      if (n.home === "INBOX") {
        var acts = el("div", { cls: "acts" }, [el("span", { cls: "small muted", text: "File it yourself (no AI): " })]);
        ["task", "idea", "knowledge", "diary", "someday", "archive"].forEach(function (k) {
          acts.appendChild(el("button", { type: "button", text: k, onclick: function () {
            api("/mobile/file", { record_id: n.id, kind: k }).then(function (r) {
              if (!r.ok) { alert(r.error); return; } v.hidden = true; renderNotes();
            }, function () { alert("Couldn't reach Jarvis."); });
          } }));
        });
        v.appendChild(acts);
      }
      v.hidden = false; v.scrollIntoView({ block: "start" });
    }, notesFail);
  }

  // ---- Jarvis Improvements -----------------------------------------------------------------------------------
  // Written to the phone first (an outbox in IndexedDB), then sent with a client id made here, so a
  // retry after a dropped connection can never make a second copy on the PC. Submitting only records
  // the request: nothing on the PC changes and nothing is started.
  var IMP_KINDS = { feature: "Feature request", bug: "Bug", improvement: "Improvement" };
  var IMP_STATUS = { "new": "New", needs_info: "Needs your input", in_review: "In review", in_development: "In development",
    implemented: "Implemented", deployed: "Deployed", verified: "Verified by you", completed: "Completed", declined: "Not doing" };
  var IMP_CLOSED = { verified: 1, completed: 1, declined: 1 };     // the PC sends its own list; this is the fallback
  var OUTBOX = "improvementsOutbox", IMP_CACHE = "improvementsCache";
  ui.impKind = "feature";
  Object.keys(IMP_KINDS).forEach(function (k) {
    $("imp-kinds").appendChild(el("button", { type: "button", cls: "chip", role: "radio", "data-kind": k, text: IMP_KINDS[k],
      onclick: function () { pickKind(k); } }));
  });
  function pickKind(k) {
    ui.impKind = k;
    Array.prototype.forEach.call($("imp-kinds").children, function (b) { b.setAttribute("aria-checked", b.dataset.kind === k); });
  }
  pickKind("feature");
  function outbox() { return store.getMeta(OUTBOX).then(function (x) { return x || []; }); }

  $("imp-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var title = $("imp-title").value.replace(/\s+/g, " ").trim(), desc = $("imp-desc").value.trim();
    if (!title) { say("imp-msg", "Give it a short title.", "err"); $("imp-title").focus(); return; }
    if (title.length > 120) { say("imp-msg", "Keep the title under 120 characters; put the detail in the description.", "err"); return; }
    var item = { client_id: JarvisStore.uuid(), kind: ui.impKind, title: title, description: desc, created: JarvisStore.nowIso() };
    $("imp-send").disabled = true;
    outbox().then(function (list) { list.push(item); return store.setMeta(OUTBOX, list); }).then(function () {
      $("imp-title").value = ""; $("imp-desc").value = "";
      say("imp-msg", "Saved on this phone. Sending to your PC…");
      askPersist();
      return flushImprovements();
    }).then(function (r) {
      if (r && r.sent.indexOf(item.client_id) >= 0 && r.dup[item.client_id]) say("imp-msg", "Already on your PC as " + r.ids[item.client_id] + ", so no second copy was made.", "ok");
      else if (r && r.sent.indexOf(item.client_id) >= 0) say("imp-msg", "Submitted ✓ It's on your PC as " + r.ids[item.client_id] + ".", "ok");
      else if (r && r.rejected[item.client_id]) say("imp-msg", "Not accepted: " + r.rejected[item.client_id], "err");
      else say("imp-msg", "Saved on this phone. It will be sent when your PC can be reached.", "warn");
    }, function (e) { say("imp-msg", "Couldn't save it on this phone: " + e.message, "err"); })
      .then(function () { $("imp-send").disabled = false; renderImprove(); });
  });

  // Sends whatever waits in the outbox, oldest first; stops at the first connection problem.
  function flushImprovements() {
    var res = { sent: [], ids: {}, rejected: {}, dup: {} };
    if (ui.flushing) return ui.flushing;
    if (store.state.connection === "offline") return Promise.resolve(res);
    ui.flushing = outbox().then(function (list) {
      var todo = list.filter(function (i) { return !i.rejected; });
      return todo.reduce(function (p, it) {
        return p.then(function (go) {
          if (!go) return false;
          return api("/mobile/improvements", { client_id: it.client_id, kind: it.kind, title: it.title, description: it.description })
            .then(function (j) {
              if (j.ok) { res.sent.push(it.client_id); res.ids[it.client_id] = j.item.id; if (j.duplicate) res.dup[it.client_id] = true; }
              else { res.rejected[it.client_id] = j.error || "refused"; }
              return outbox().then(function (cur) {
                cur = cur.filter(function (x) { return x.client_id !== it.client_id || !j.ok; });
                cur.forEach(function (x) { if (x.client_id === it.client_id && !j.ok) x.rejected = j.error || "refused"; });
                return store.setMeta(OUTBOX, cur);
              }).then(function () { return true; });
            }, function () { return false; });             // offline / signed out: keep it for later
        });
      }, Promise.resolve(true));
    }).then(function () { ui.flushing = null; renderImpBadge(); return res; },
            function (e) { ui.flushing = null; throw e; });
    return ui.flushing;
  }

  function statusPill(s) { return el("span", { cls: "pill st-" + s, text: IMP_STATUS[s] || s }); }
  function impItem(it, waiting) {
    var meta = el("div", { cls: "meta" }, [
      waiting ? el("span", { cls: "pill " + (it.rejected ? "fail" : "phone"), text: it.rejected ? "Not accepted" : "Waiting to send" })
              : statusPill(it.status),
      el("span", { text: IMP_KINDS[it.kind] || it.kind }),
      it.id ? el("span", { text: it.id + (it.legacy_id ? " · " + it.legacy_id : "") }) : null,
      el("span", { text: when(it.created) })]);
    var li = el("li", { cls: "tap", onclick: function () { openImprovement(it, waiting); } }, [el("div", { cls: "imp-title", text: it.title }), meta]);
    if (!waiting && it.remaining && !IMP_CLOSED[it.status]) li.appendChild(el("div", { cls: "small warn", text: "Still open: " + it.remaining }));
    if (waiting && it.rejected) {
      li.appendChild(el("div", { cls: "small warn", text: it.rejected }));
      li.appendChild(el("div", { cls: "acts" }, [el("button", { type: "button", text: "Delete", onclick: function (ev) {
        ev.stopPropagation();
        outbox().then(function (cur) { return store.setMeta(OUTBOX, cur.filter(function (x) { return x.client_id !== it.client_id; })); })
          .then(renderImprove);
      } })]));
    }
    return li;
  }
  function openImprovement(it, waiting) {
    var v = $("imp-view"); clear(v);
    v.appendChild(el("div", { cls: "row" }, [el("b", { cls: "grow", text: it.title }),
      el("button", { type: "button", cls: "ghost", text: "Close", onclick: function () { v.hidden = true; } })]));
    var dl = el("dl", { cls: "facts" });
    fact(dl, "Status", waiting ? (it.rejected ? "Not accepted by the PC" : "Waiting on this phone to be sent") : (IMP_STATUS[it.status] || it.status));
    fact(dl, "Type", IMP_KINDS[it.kind] || it.kind);
    if (it.id) fact(dl, "Reference", it.id + (it.legacy_id ? " (earlier " + it.legacy_id + ")" : ""));
    fact(dl, "Submitted", when(it.created));
    if (it.updated && it.updated !== it.created) fact(dl, "Last change", when(it.updated));
    if (it.source) fact(dl, "From", it.source);
    v.appendChild(dl);
    v.appendChild(el("pre", { text: it.description || "(no description)" }));
    if (it.remaining) { v.appendChild(el("h2", { text: "Still open" })); v.appendChild(el("p", { text: it.remaining })); }
    if ((it.links || []).length) {
      v.appendChild(el("h2", { text: "Evidence" }));
      var lk = el("ul", { cls: "plain small" });
      it.links.forEach(function (l) { lk.appendChild(el("li", { text: l.type + ": " + l.ref + (l.label ? " — " + l.label : "") })); });
      v.appendChild(lk);
    }
    if (!waiting && (it.history || []).length > 1) {
      v.appendChild(el("h2", { text: "History" }));
      var ul = el("ul", { cls: "plain small" });
      it.history.forEach(function (h) { ul.appendChild(el("li", { text: when(h.at) + " · " + (IMP_STATUS[h.status] || h.status) + (h.note ? " — " + h.note : "") })); });
      v.appendChild(ul);
    }
    v.hidden = false; v.scrollIntoView({ block: "start", behavior: "smooth" });
  }
  function renderImpBadge() {
    outbox().then(function (list) { var b = $("imp-tile-badge"); b.hidden = !list.length; b.textContent = list.length; });
  }
  function renderImprove() {
    renderImpBadge();
    var ticket = ui.impTicket = (ui.impTicket || 0) + 1;
    Promise.all([outbox(), store.getMeta(IMP_CACHE)]).then(function (r) {
      var waiting = r[0], cached = r[1];
      var draw = function (items, note) {
        if (ticket !== ui.impTicket) return;
        var ul = $("imp-list"); clear(ul);
        waiting.slice().reverse().forEach(function (it) { ul.appendChild(impItem(it, true)); });
        // still-open requests first, then the ones that are done; newest first within each
        var open = (items || []).filter(function (it) { return !IMP_CLOSED[it.status]; });
        var done = (items || []).filter(function (it) { return IMP_CLOSED[it.status]; });
        open.forEach(function (it) { ul.appendChild(impItem(it, false)); });
        if (done.length && (open.length || waiting.length)) ul.appendChild(el("li", { cls: "muted small", text: "Done" }));
        done.forEach(function (it) { ul.appendChild(impItem(it, false)); });
        $("imp-count").textContent = waiting.length + (items || []).length;
        $("imp-note").textContent = note || "";
        if (!ul.children.length) ul.appendChild(el("li", { cls: "muted", text: "No requests yet. Your first one goes above." }));
      };
      var c = store.state.connection;
      if (c !== "online") {
        var why = c === "offline" ? "Your PC can't be reached" : c === "signed_out" ? "This phone isn't signed in" : "Connecting to your PC…";
        draw(cached && cached.items, cached ? why + (c === "offline" || c === "signed_out" ? ": showing the list from " + when(cached.at) + "." : "")
                                            : why + (c === "offline" || c === "signed_out" ? ": the list shows once it's back. New requests wait on this phone." : ""));
        return;
      }
      draw(cached && cached.items, "Updating…");
      api("/mobile/improvements").then(function (j) {
        if (j.statuses) j.statuses.forEach(function (s) { IMP_STATUS[s.id] = s.label; });
        if (j.closed) { IMP_CLOSED = {}; j.closed.forEach(function (s) { IMP_CLOSED[s] = 1; }); }
        store.setMeta(IMP_CACHE, { at: JarvisStore.nowIso(), items: j.items || [] });
        outbox().then(function (w) { waiting = w; draw(j.items, ""); });
      }, function (e) { draw(cached && cached.items, e.signedOut ? "Not signed in: pair this phone to send and see requests." : "Couldn't reach Jarvis just now."); });
    });
  }
  $("open-improve").addEventListener("click", function () { show("improve"); });

  // ---- Settings: the PC's AI-model and address settings ----------------------------------------------------
  // Everything is checked and saved by the PC; this screen only shows what the PC reports back.
  var ADDRESS = { sir: "Sir", madam: "Madam", name: "My name", none: "Nothing (no title)" };
  function section(title, kids, key) {
    var s = el("section", { cls: "card" }, [el("h2", { text: title })].concat(kids));
    if (key) { s.dataset.key = key; s.appendChild(el("p", { cls: "msg small card-msg", role: "status" })); }
    return s;
  }
  // a confirmation or error shown in the card that was used (the top line can be scrolled out of sight)
  function sayIn(key, text, kind) {
    say("set-msg", "");
    var n = key && document.querySelector('#set-body [data-key="' + key + '"] .card-msg');
    if (n) { n.textContent = text; n.className = "msg small card-msg" + (kind ? " " + kind : ""); }
    else say("set-msg", text, kind);
  }
  function select(id, options, value) {
    var s = el("select", { id: id });
    options.forEach(function (o) { var op = el("option", { value: o[0], text: o[1] }); if (o[0] === value) op.selected = true; s.appendChild(op); });
    return s;
  }
  function renderSettings(keepMsg) {
    var body = $("set-body");
    if (!keepMsg) say("set-msg", "");
    if (store.state.connection !== "online") {
      clear(body);
      var c = store.state.connection;
      body.appendChild(el("p", { cls: "muted", text: c === "signed_out" ? "Pair this phone to see Jarvis's settings."
        : c === "offline" ? "Settings live on your PC, which can't be reached just now." : "Connecting to your PC…" }));
      return;
    }
    if (!body.children.length) body.appendChild(el("p", { cls: "muted", text: "Loading settings from your PC…" }));
    api("/mobile/settings").then(function (j) {
      if (!j.ok) { clear(body); body.appendChild(el("p", { cls: "msg err", text: j.error })); return; }
      drawSettings(j);
    }, function (e) { clear(body); body.appendChild(el("p", { cls: "msg err", text: e.signedOut ? "Not signed in." : "Couldn't reach Jarvis." })); });
  }
  function saveSettings(changes, key, btn, okText) {
    btn.disabled = true; var was = btn.textContent; btn.textContent = "Saving…";
    sayIn(key, "Saving on your PC…");
    changes.version = ui.settingsVersion;
    api("/mobile/settings", changes, 30000).then(function (j) {
      if (!j.ok) {
        if (j.stale && j.settings) drawSettings(j.settings);
        else { btn.disabled = false; btn.textContent = was; }
        sayIn(key, j.error || "Not saved.", "err");
        return;
      }
      drawSettings(j);
      sayIn(key, okText(j), "ok");
    }, function (e) {
      btn.disabled = false; btn.textContent = was;
      sayIn(key, e.signedOut ? "Not signed in: nothing was changed." : "Couldn't reach Jarvis, so nothing was changed.", "err");
    });
  }
  function drawSettings(j) {
    ui.settingsVersion = j.version;
    var body = $("set-body"); clear(body);

    // 1. local model (shared with the PC, saved in its settings)
    var L = j.local, ready = L.status === "ok";
    var lstate = el("p", { cls: "small " + (ready ? "ok-text" : "warn") },
      [ready ? "Ready on your PC." : (L.message || "The local AI isn't ready (" + L.status + ").")]);
    var lkids = [el("div", { cls: "current" }, [el("span", { cls: "muted", text: "In use: " }), el("b", { text: L.model || "none" })]), lstate];
    if (L.choices && L.choices.length) {
      var opts = L.choices.map(function (n) { return [n, n]; });
      if (L.model && L.choices.indexOf(L.model) < 0 && L.choices.indexOf(L.model + ":latest") < 0) opts.unshift([L.model, L.model + " (not installed)"]);
      var ls = select("set-local", opts, L.choices.indexOf(L.model) >= 0 ? L.model : (L.choices.indexOf(L.model + ":latest") >= 0 ? L.model + ":latest" : L.model));
      var lb = el("button", { type: "button", cls: "primary", text: "Use this model" });
      lb.addEventListener("click", function () {
        if (ls.value === L.model) { sayIn("local", ls.value + " is already in use.", "ok"); return; }
        saveSettings({ local_model: ls.value }, "local", lb, function (r) {
          return "Saved on your PC: local chats now use " + r.local.model + (r.local.status === "ok" ? "." : " (" + (r.local.message || r.local.status) + ")")
            + " The first reply may take ~30 s while it loads.";
        });
      });
      lkids.push(el("label", {}, ["Installed on your PC (" + L.choices.length + ")", ls]), lb);
    } else {
      lkids.push(el("p", { cls: "small muted", text: "The installed models can't be listed just now, so the model can't be changed from here." }));
    }
    lkids.push(el("p", { cls: "small muted", text: "Shared with the PC: local chats on both use it. Saved, so it stays after Jarvis restarts." }));
    body.appendChild(section("Local AI model (on your PC)", lkids, "local"));

    // 2. cloud model (this phone's cloud chats, until Jarvis restarts)
    var C = j.cloud;
    var copts = [["", C.default_label]].concat(C.choices.map(function (c) { return [c.slug, c.label + (c.tier === "paid" ? " (paid)" : "")]; }));
    var cs = select("set-cloud", copts, C.current || "");
    var cb = el("button", { type: "button", cls: "primary", text: "Use for cloud chats" });
    cb.addEventListener("click", function () {
      saveSettings({ cloud_model: cs.value || null }, "cloud", cb, function (r) {
        return "Cloud chats on " + r.cloud.scope + " now use " + (r.cloud.label || r.cloud.default_label) + " (until Jarvis restarts).";
      });
    });
    body.appendChild(section("Cloud AI model", [
      el("div", { cls: "current" }, [el("span", { cls: "muted", text: "In use on " + C.scope + ": " }), el("b", { text: C.label || C.default_label })]),
      el("label", {}, ["Choose", cs]), cb,
      el("p", { cls: "small muted", text: "Only for " + C.scope + "'s Cloud chats; the PC keeps its own choice. Lasts until Jarvis restarts, like the PC's brain swap."
        + " Paid models use your OpenRouter credit." + (C.key_set ? "" : " No OpenRouter key is set on the PC, so cloud chats can't run.") })], "cloud"));

    // 3. which AI this phone's chat uses (the same switch as the Chat tab)
    var seg = el("div", { cls: "seg" });
    [["local", "Local (PC)"], ["cloud", "Cloud"]].forEach(function (m) {
      seg.appendChild(el("button", { type: "button", "data-mode": m[0], role: "radio", "aria-checked": String(j.chat_mode === m[0]), text: m[1],
        onclick: function () {
          api("/chat/mode", { mode: m[0] }).then(function (r) {
            if (r.ok === false) { sayIn("mode", r.error, "err"); return; }
            var done = "This phone's chat now uses " + (r.mode === "local" ? "the local model on your PC." : "the cloud AI.");
            api("/mobile/settings").then(function (s) { if (s.ok) drawSettings(s); sayIn("mode", done, "ok"); },
                                         function () { sayIn("mode", done, "ok"); });
          }, function () { sayIn("mode", "Couldn't reach Jarvis, so nothing was changed.", "err"); });
        } }));
    });
    body.appendChild(section("Chat on this phone uses", [seg,
      el("p", { cls: "small muted", text: "Local keeps the conversation on your PC; Cloud sends it to the cloud AI. Same switch as the Chat tab." })], "mode"));

    // 4. how Jarvis addresses you (personality; shared with the PC)
    var A = j.address;
    var as = select("set-addr", A.choices.map(function (c) { return [c, ADDRESS[c] || c]; }), A.mode);
    var nm = el("input", { id: "set-name", maxlength: "40", placeholder: "Your name", value: A.user_name });
    var nmLabel = el("label", {}, ["Your name", nm]); nmLabel.hidden = as.value !== "name";
    as.addEventListener("change", function () { nmLabel.hidden = as.value !== "name"; });
    var ab = el("button", { type: "button", cls: "primary", text: "Save" });
    ab.addEventListener("click", function () {
      if (as.value === "name" && !nm.value.trim()) { sayIn("addr", "Type the name you'd like to be called.", "err"); nm.focus(); return; }
      var ch = { address: as.value }; if (as.value === "name") ch.user_name = nm.value.trim();
      saveSettings(ch, "addr", ab, function () { return "Saved on your PC: Jarvis's replies use it from now on, on the PC and here."; });
    });
    body.appendChild(section("How Jarvis addresses you", [el("label", {}, ["Jarvis calls you", as]), nmLabel, ab], "addr"));

    // 5. honest about what isn't here
    body.appendChild(section("Voice", [el("p", { cls: "small muted",
      text: "Jarvis speaks through the PC's browser voices, picked on the PC. This app has no voice output yet, so there's no voice setting here." })]));
    body.appendChild(section("Only on the PC", [el("p", { cls: "small muted",
      text: "API keys, the stronger-AI (premium) setup, connected accounts and pairing stay on the PC: they're never sent to the phone." })]));
  }
  $("open-settings").addEventListener("click", function () { show("settings"); });
  $("open-settings2").addEventListener("click", function () { show("settings"); });
  $("set-reload").addEventListener("click", function () { renderSettings(); });
  Array.prototype.forEach.call(document.querySelectorAll(".js-back"), function (b) {
    b.addEventListener("click", function () { show(ui.back && ui.back !== "pair" ? ui.back : "tasks"); });
  });

  // ---- more ------------------------------------------------------------------------------------------------
  function fact(dl, k, v) { dl.appendChild(el("dt", { text: k })); dl.appendChild(el("dd", { text: v })); }
  function renderMore() {
    $("app-version").textContent = "Jarvis Mobile " + VERSION;
    Promise.all([store.counts(), store.getMeta("lastSync")]).then(function (r) {
      var c = r[0], dl = $("facts"); clear(dl);
      var s = store.state;
      fact(dl, "PC", s.connection === "online" ? "connected" : s.connection === "offline" ? "not reachable" :
                    s.connection === "signed_out" ? "reachable, this phone not signed in" : "checking");
      if (s.device) fact(dl, "This phone", s.device.name);
      fact(dl, "Waiting on this iPhone", String(c.waiting) + (c.failed ? " (" + c.failed + " sync failed)" : ""));
      fact(dl, "Last sync", s.lastSync ? when(s.lastSync) : "not this session");
      if (s.lastError) fact(dl, "Last problem", s.lastError);
      if (s.nextRetry && c.waiting) fact(dl, "Next try", "in " + Math.max(1, Math.round((s.nextRetry - Date.now()) / 1000)) + " s");
      var p = navigator.storage && navigator.storage.persisted ? navigator.storage.persisted() : Promise.resolve(null);
      p.then(function (yes) {
        fact(dl, "Phone storage", yes ? "kept (the browser agreed not to clear it on its own)"
                                     : "may be cleared by the browser if space runs short — sync often");
      });
    });
    var ul = $("dev-list"); clear(ul);
    if (store.state.connection !== "online") { ul.appendChild(el("li", { cls: "muted", text: "Shown when your PC is reachable." })); return; }
    api("/mobile/devices").then(function (j) {
      (j.devices || []).forEach(function (d) {
        var li = el("li", {}, [el("div", { text: d.name + (d.this ? " (this phone)" : "") }),
          el("div", { cls: "meta", text: d.status + " · last seen " + when(d.last_seen) })]);
        if (d.status === "active" && !d.this) li.appendChild(el("div", { cls: "acts" }, [el("button", { type: "button", text: "Revoke",
          onclick: function () {
            if (!confirm("Sign " + d.name + " out of Jarvis for good?")) return;
            api("/mobile/devices/revoke", { id: d.id }).then(renderMore, function () { alert("Couldn't reach Jarvis."); });
          } })]));
        ul.appendChild(li);
      });
    }, function () {});
  }
  $("sync-now").addEventListener("click", function () {
    say("sync-msg", "Checking…");
    store._resetBackoff();
    store.ping().then(function (j) {
      if (!j.signed_in) { say("sync-msg", "Your PC answered, but this phone isn't signed in. Pair it again.", "err"); return; }
      return store.sync().then(function (r) {
        say("sync-msg", r.confirmed ? r.confirmed + " saved to Jarvis (confirmed by your PC)." : (r.failed ? r.failed + " sync failed (see Capture)." : r.stoppedBy ? "Couldn't finish; everything unconfirmed stays on this iPhone." : "Nothing waiting."), r.failed || r.stoppedBy ? "err" : "ok");
        afterSync();
      });
    }, function () { say("sync-msg", "Your PC can't be reached. Everything stays on the phone and goes later.", "err"); renderMore(); });
  });
  $("signout").addEventListener("click", function () {
    store.counts().then(function (c) {
      var warn = c.waiting ? "\n\n" + c.waiting + " entries are still waiting on this phone. They stay here and go to your PC after you pair again." : "";
      if (!confirm("Sign this phone out of Jarvis? You'll need a new pairing code from the PC." + warn)) return;
      api("/mobile/signout", {}).then(function () { setConn("signed_out"); show("pair"); },
        function () { alert("Couldn't reach Jarvis to sign out. Revoke this phone from the PC instead."); });
    });
  });

  // ---- keep a copy of what hasn't synced (browser storage can be cleared) ---------------------------------
  function exportMsg(text, kind) { say("export-msg", text, kind); if (ui.view === "capture") say("cap-msg", text, kind); }
  function copyWaiting() {
    store.exportText().then(function (x) {
      if (!x.count) { exportMsg("Nothing waiting: everything is saved to Jarvis.", "ok"); return; }
      var done = function () { exportMsg(x.count + " copied. Paste them into Notes, Mail or anywhere safe.", "ok"); };
      var fallback = function () { if (fallbackCopy(x.text)) done(); else manualCopy(x.text); };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(x.text).then(done, fallback);
      else fallback();
    });
  }
  function fallbackCopy(text) {
    var t = el("textarea", { readonly: "" }); t.value = text; t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select(); t.setSelectionRange(0, text.length);
    var ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    t.remove(); return ok;
  }
  function manualCopy(text) {
    if (ui.view !== "capture") show("capture");
    var v = $("export-view"); clear(v);
    var t = el("textarea", { rows: "10", readonly: "" }); t.value = text;
    v.appendChild(el("div", { cls: "row" }, [el("span", { cls: "small grow", text: "Copying wasn't allowed: select the text below and copy it yourself." }),
      el("button", { type: "button", cls: "ghost", text: "Close", onclick: function () { v.hidden = true; } })]));
    v.appendChild(t); v.hidden = false; v.scrollIntoView({ block: "start" }); t.focus(); t.select();
  }
  function exportFile() {
    store.exportText().then(function (x) {
      if (!x.count) { exportMsg("Nothing waiting: everything is saved to Jarvis.", "ok"); return; }
      var name = "jarvis-unsynced-" + JarvisStore.nowIso().slice(0, 16).replace(/[:T]/g, "-") + ".txt";
      var body = x.text + "\n\n---- machine-readable copy ----\n" + x.json;
      var file = typeof File !== "undefined" ? new File([body], name, { type: "text/plain" }) : null;
      if (file && navigator.canShare && navigator.canShare({ files: [file] })) {
        // iPhone: the share sheet offers Save to Files, Notes, Mail...
        navigator.share({ files: [file], title: "Jarvis: unsynced entries" }).catch(function () {});
        return;
      }
      var url = URL.createObjectURL(new Blob([body], { type: "text/plain" }));
      var a = el("a", { href: url, download: name });
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
      exportMsg("Saved " + name + " (" + x.count + " entries).", "ok");
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll(".js-copy"), function (b) { b.addEventListener("click", copyWaiting); });
  Array.prototype.forEach.call(document.querySelectorAll(".js-export"), function (b) { b.addEventListener("click", exportFile); });

  // ---- the on-screen keyboard (iPhone): keep the chat box above it, hide the tab bar while typing --------
  if (window.visualViewport) {
    var vv = window.visualViewport;
    var onVV = function () {
      var kb = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
      var open = kb > 120;
      document.body.classList.toggle("kb", open);
      document.documentElement.style.setProperty("--kb", (open ? kb : 0) + "px");
    };
    vv.addEventListener("resize", onVV); vv.addEventListener("scroll", onVV);
  }

  // ---- start ---------------------------------------------------------------------------------------------
  window.addEventListener("online", function () { store._resetBackoff(); check(); checkForUpdate(); });
  window.addEventListener("offline", function () { setConn("offline"); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { store._resetBackoff(); check(); checkForUpdate(); } });
  window.addEventListener("pageshow", function (ev) { if (ev.persisted) { check(); checkForUpdate(); } });   // iOS restoring the app from memory
  setInterval(function () {
    if (document.hidden) return;
    store.counts().then(function (c) { if (c.waiting || store.state.connection !== "online") check(); });
  }, 60000);

  // ---- app updates (2026-10-21) ----------------------------------------------------------------------------
  // iPhone keeps a Home Screen app in memory and resumes it rather than reloading, so a new version
  // could sit unseen. Coming back to the screen asks for an update check (sw.js fetches the whole app
  // as one set); when a new version is stored, or a new service worker takes over, the page reloads
  // into it -- unless something is being typed, then a bar offers "Update now". Captures and
  // waiting entries are in IndexedDB, so a reload never loses them.
  var swReg = null, hadController = !!(navigator.serviceWorker && navigator.serviceWorker.controller);
  function checkForUpdate() {
    if (!swReg) return;
    swReg.update().catch(function () { /* offline: try next time */ });
    var c = navigator.serviceWorker.controller;
    if (c) c.postMessage({ type: "jarvis-check-update" });
  }
  function typing() {
    var ids = ["cap-text", "chat-text", "imp-title", "imp-desc", "mem-new", "set-name"];
    return ui.busy || ui.editing || ids.some(function (id) { var n = $(id); return n && n.value && n.value.trim() && id !== "set-name"; });
  }
  function applyUpdate() {
    if (ui.updating) return;
    var last = 0;
    try { last = +sessionStorage.getItem("jarvis.updatedAt") || 0; } catch (e) { /* private mode */ }
    if (typing() || Date.now() - last < 15000) { $("update-bar").hidden = false; return; }   // never a reload loop
    reloadNow();
  }
  function reloadNow() {
    ui.updating = true;
    try { sessionStorage.setItem("jarvis.updatedAt", String(Date.now())); } catch (e) { /* private mode */ }
    location.reload();
  }
  $("update-now").addEventListener("click", reloadNow);
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.addEventListener("message", function (ev) {
      if (ev.data && ev.data.type === "jarvis-app-updated") applyUpdate();
    });
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      if (hadController) applyUpdate();               // a newer service worker took over this page
      hadController = true;
    });
    navigator.serviceWorker.register("sw.js", { scope: "./" }).then(function (reg) { swReg = reg; },
      function () { /* offline shell unavailable */ });
  }
  store.recover().then(function () {
    var v = "capture";
    try { v = localStorage.getItem("jarvis.view") || "capture"; } catch (e) { /* private mode */ }
    show(v);
    check();
  });
})();
