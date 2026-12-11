/* ───────────────────────────────────────────────────────────────────────────
   records.js — every day's / shift's report, kept in the database.

   A report page registers itself once:

     Records.attach({
       kind:    "attendance",                        // or a function, for pages
                                                     // that hold two reports
       key:     () => ({ report_date, shift, crew }),// what identifies a record
       collect: () => ({ data, summary, entries }),  // the page -> a record
       apply:   (data) => { ... },                   // a record -> the page
       reset:   () => { ... },                       // regenerate from the roster
       watch:   ["#report-date", "#report-shift"],   // changing these reloads
       mount:   "#records-bar"                       // where the strip goes
     });

   What it then does:
     · loads the stored record when the page opens, or when the date / shift /
       crew changes, so corrections typed in yesterday are still there today
     · writes the record whenever the report is exported — "Save & Download" and
       "Save & Share on WhatsApp" both commit, which is what makes the data
       accumulate without anyone having to remember a separate step
     · shows who saved it last and when
     · refuses to quietly overwrite someone else's save

   The commit runs alongside the export rather than before it: the share sheet
   needs the tap that opened it to still count as a user action, so nothing
   waits on the network.
   ─────────────────────────────────────────────────────────────────────────── */

(function (window, document) {
  "use strict";

  var cfg = null;
  var state = {
    id: null,
    version: null,
    savedJson: null,       // what the database holds, as the page would collect it
    savedBy: "",
    savedAt: null,
    isLate: false,
    loading: false,
    saving: false
  };

  /* Tokens with literal fallbacks: the strip is dropped into pages that load
     app/ui.css and into ones that don't, and has to look deliberate in both. */
  var CSS =
    ".rec-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;" +
    "font:600 12.5px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;" +
    "background:var(--t-surface,#f4f7fb);border:1px solid var(--t-line,#dbe4ef);" +
    "border-radius:var(--t-r,10px);box-shadow:var(--t-shadow-1,none);" +
    "padding:10px 14px;margin:0 0 16px;color:var(--t-ink-soft,#36506b);}" +
    ".rec-dot{width:9px;height:9px;border-radius:50%;background:#b6c3d2;flex:0 0 auto;}" +
    ".rec-bar.is-saved .rec-dot{background:#17994f;}" +
    ".rec-bar.is-new .rec-dot{background:#c98a12;}" +
    ".rec-bar.is-busy .rec-dot{background:#2a6bb5;}" +
    ".rec-bar.is-error .rec-dot{background:#c62828;}" +
    ".rec-text{flex:1 1 220px;min-width:0;color:var(--t-ink,#36506b);}" +
    ".rec-sub{display:block;font-weight:500;color:var(--t-ink-faint,#6b7c90);font-size:11.5px;}" +
    ".rec-btn{border:1px solid var(--t-line,#c6d3e2);background:var(--t-surface-2,#fff);" +
    "color:var(--t-ink,#1a365d);border-radius:var(--t-r-sm,6px);" +
    "font:650 13px inherit;padding:9px 14px;min-height:40px;cursor:pointer;}" +
    ".rec-btn:hover:not(:disabled){filter:brightness(.97);}" +
    ".rec-btn:disabled{opacity:.55;cursor:progress;}" +
    ".rec-btn.primary{background:var(--t-navy-700,#1a365d);color:#fff;" +
    "border-color:var(--t-navy-700,#1a365d);}" +
    ".rec-late{background:var(--t-warn-bg,#fef3c7);color:var(--t-warn,#92400e);" +
    "border-radius:4px;padding:2px 7px;font-size:11px;}" +
    "@media print{.rec-bar{display:none !important;}}" +
    "@media (max-width:620px){.rec-btn{flex:1 1 auto;}}";

  function injectCss() {
    if (document.getElementById("rec-style")) return;
    var s = document.createElement("style");
    s.id = "rec-style";
    s.textContent = CSS;
    (document.head || document.documentElement).appendChild(s);
  }

  /* ── helpers ────────────────────────────────────────────────────────────── */

  function kindOf() {
    return typeof cfg.kind === "function" ? cfg.kind() : cfg.kind;
  }

  function keyOf() {
    var k = cfg.key() || {};
    return {
      report_date: k.report_date || k.date || "",
      shift: k.shift || null,
      crew: k.crew || null
    };
  }

  function sameRecord(a, b) {
    return a.kind === b.kind && a.report_date === b.report_date &&
           (a.shift || "") === (b.shift || "") && (a.crew || "") === (b.crew || "");
  }

  function stamp(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d)) return "";
    var day = d.toLocaleDateString(undefined, { day: "2-digit", month: "short" });
    var time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    var today = new Date();
    var isToday = d.toDateString() === today.toDateString();
    return (isToday ? "today" : day) + " at " + time;
  }

  function note(message) {
    if (window.ReportShare && ReportShare.toast) ReportShare.toast(message);
  }

  /* ── keeping typed-in markup safe ───────────────────────────────────────────
     Some reports (the manpower grid, for one) are editable cells, so what gets
     stored is the cell's own markup. Anyone can paste rich text into those
     cells, and the next person to open the record — often an administrator —
     would then run whatever came with it. Both directions go through this:
     stored clean, and cleaned again on the way back in. */

  var ALLOWED_TAGS = ["DIV", "SPAN", "BR", "B", "I", "U", "STRONG", "EM", "P", "SMALL"];

  function clean(html) {
    if (!html) return "";
    var doc = document.implementation.createHTMLDocument("");
    doc.body.innerHTML = String(html);

    (function walk(node) {
      var children = Array.prototype.slice.call(node.childNodes);
      children.forEach(function (child) {
        if (child.nodeType === 3) return;                       // text is fine
        if (child.nodeType !== 1) { child.remove(); return; }   // comments etc.
        if (ALLOWED_TAGS.indexOf(child.tagName) === -1) {
          // keep what it said, drop the element itself
          var text = doc.createTextNode(child.textContent || "");
          child.parentNode.replaceChild(text, child);
          return;
        }
        Array.prototype.slice.call(child.attributes).forEach(function (attr) {
          var name = attr.name.toLowerCase();
          var keep = name === "class" ||
                     (name === "style" && !/url\s*\(|expression/i.test(attr.value));
          if (!keep) child.removeAttribute(attr.name);
        });
        walk(child);
      });
    })(doc.body);

    return doc.body.innerHTML;
  }

  /* ── the strip ──────────────────────────────────────────────────────────── */

  var bar = null;

  function buildBar() {
    injectCss();
    var host = typeof cfg.mount === "string"
      ? document.querySelector(cfg.mount)
      : (typeof cfg.mount === "function" ? cfg.mount() : cfg.mount);
    if (!host) return;

    host.classList.add("rec-bar", "no-print");
    host.innerHTML =
      '<span class="rec-dot"></span>' +
      '<span class="rec-text">Checking for a saved record…</span>' +
      '<button type="button" class="rec-btn primary" data-rec="save">Save to database</button>' +
      '<button type="button" class="rec-btn" data-rec="revert" hidden>Revert to roster</button>';
    bar = host;

    host.querySelector('[data-rec="save"]').onclick = function () { saveNow(); };
    var revert = host.querySelector('[data-rec="revert"]');
    if (cfg.reset) {
      revert.hidden = false;
      revert.onclick = function () {
        if (!window.confirm("Rebuild this report from the duty roster?\n\n" +
                            "The saved record stays in the database — this only " +
                            "refills the form on screen.")) return;
        cfg.reset();
        note("Rebuilt from the roster. Nothing was deleted.");
      };
    }
  }

  function show(status, text, sub) {
    if (!bar) return;
    bar.classList.remove("is-saved", "is-new", "is-busy", "is-error");
    bar.classList.add("is-" + status);
    var html = "<span>" + (text || "") + "</span>";
    if (sub) html += '<span class="rec-sub">' + sub + "</span>";
    if (state.isLate) html += ' <span class="rec-late">entered late</span>';
    bar.querySelector(".rec-text").innerHTML = html;
    var save = bar.querySelector('[data-rec="save"]');
    if (save) save.disabled = state.saving || state.loading;
  }

  function describe() {
    if (state.saving) return show("busy", "Saving…");
    if (state.loading) return show("busy", "Loading the saved record…");
    if (!state.id) {
      return show("new", "Not saved yet",
                  "This date and shift has no record. Saving or exporting creates one.");
    }
    var who = state.savedBy ? ("by " + App.esc(state.savedBy)) : "";
    show("saved", "Saved " + who + " " + stamp(state.savedAt),
         "Version " + state.version + " — every change is kept in the record's history.");
  }

  /* ── loading ────────────────────────────────────────────────────────────── */

  function forget() {
    state.id = null;
    state.version = null;
    state.savedJson = null;
    state.savedBy = "";
    state.savedAt = null;
    state.isLate = false;
  }

  function reload() {
    if (!cfg) return Promise.resolve();      // a page may call this while booting
    var kind = kindOf();
    var key = keyOf();
    if (!key.report_date) return Promise.resolve();

    forget();
    state.loading = true;
    describe();

    var q = "?kind=" + encodeURIComponent(kind) + "&date=" + encodeURIComponent(key.report_date);
    if (key.shift) q += "&shift=" + encodeURIComponent(key.shift);
    if (key.crew) q += "&crew=" + encodeURIComponent(key.crew);

    return App.api("/api/reports/current" + q).then(function (res) {
      state.loading = false;
      // the date or shift may have moved on while the request was in flight
      var now = keyOf();
      now.kind = kindOf();
      key.kind = kind;
      if (!sameRecord(key, now)) return;

      if (!res.found) { describe(); return; }
      var rep = res.report;
      state.id = rep.id;
      state.version = rep.version;
      state.savedBy = rep.saved_by_name || rep.saved_by;
      state.savedAt = rep.updated_at;
      state.isLate = rep.is_late;
      try {
        cfg.apply(rep.data || {});
      } catch (err) {
        note("The saved record could not be put back on screen: " + err.message);
      }
      state.savedJson = snapshot();
      describe();
    }).catch(function (err) {
      state.loading = false;
      if (err.status === 403) { show("error", "No access to saved records."); return; }
      show("error", "Could not reach the saved records", App.esc(err.message));
    });
  }

  function snapshot() {
    try {
      return JSON.stringify((cfg.collect() || {}).data || {});
    } catch (err) {
      return null;
    }
  }

  /* ── saving ─────────────────────────────────────────────────────────────── */

  function body(force) {
    var packed = cfg.collect() || {};
    var key = keyOf();
    return {
      kind: kindOf(),
      report_date: key.report_date,
      shift: key.shift,
      crew: key.crew,
      data: packed.data || {},
      summary: packed.summary || {},
      entries: packed.entries || {},
      version: state.version,
      force: !!force
    };
  }

  function put(payload) {
    state.saving = true;
    describe();
    return App.api("/api/reports", { method: "PUT", body: payload })
      .then(function (rep) {
        state.saving = false;
        state.id = rep.id;
        state.version = rep.version;
        state.savedBy = rep.saved_by_name || rep.saved_by;
        state.savedAt = rep.updated_at;
        state.isLate = rep.is_late;
        state.savedJson = JSON.stringify(payload.data);
        describe();
        return rep;
      })
      .catch(function (err) {
        state.saving = false;
        describe();
        throw err;
      });
  }

  /* Called by the Save button: a clash asks before overwriting. */
  function saveNow() {
    if (!cfg || state.saving) return Promise.resolve();
    return put(body(false)).then(function (rep) {
      note(rep.action === "created"
        ? "Record saved for this shift."
        : "Record updated — " + rep.changed_fields + " field(s) changed.");
      return rep;
    }).catch(function (err) {
      if (err.status !== 409) {
        note("Could not save the record: " + err.message);
        throw err;
      }
      var current = (err.data && err.data.detail && err.data.detail.current) || {};
      var who = current.saved_by || "Someone else";
      if (window.confirm(who + " saved this record while you were working on it.\n\n" +
                         "OK  — overwrite it with what is on screen\n" +
                         "Cancel — load their version instead")) {
        return put(body(true)).then(function (rep) {
          note("Your version was saved over " + who + "'s.");
          return rep;
        });
      }
      state.version = current.version;
      return reload();
    });
  }

  /* Called by the export buttons: never blocks, never opens a dialog. */
  function commit() {
    if (!cfg) return Promise.resolve({ status: "not-attached" });
    var now = snapshot();
    if (now !== null && now === state.savedJson) {
      return Promise.resolve({ status: "unchanged" });
    }
    return put(body(false)).then(function (rep) {
      return { status: "saved", report: rep };
    }).catch(function (err) {
      if (err.status === 409) {
        var who = ((err.data && err.data.detail && err.data.detail.current) || {}).saved_by
                  || "Someone else";
        note(who + " saved this record first, so it was not overwritten. " +
             "Press “Save to database” to replace their version.");
      } else {
        note("The report was exported but not saved: " + err.message);
      }
      return { status: "error", error: err };
    });
  }

  /* ── wiring ─────────────────────────────────────────────────────────────── */

  function watchKeys() {
    (cfg.watch || []).forEach(function (selector) {
      var el = document.querySelector(selector);
      if (!el) return;
      // added after the page's own handler, so the form is rebuilt first and the
      // stored record is then applied over it
      el.addEventListener("change", function () { reload(); });
    });
  }

  function attach(config) {
    cfg = config;
    buildBar();
    describe();
    watchKeys();
    if (window.App && App.Session && App.Session.get()) {
      reload();
    } else {
      document.addEventListener("session:ready", function () { reload(); }, { once: true });
    }
  }

  window.Records = {
    attach: attach,
    commit: commit,
    saveNow: saveNow,
    reload: reload,
    clean: clean,
    state: function () {
      return { id: state.id, version: state.version, savedBy: state.savedBy };
    }
  };
})(window, document);
