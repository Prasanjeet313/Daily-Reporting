/* ───────────────────────────────────────────────────────────────────────────
   roster-data.js — fetch the uploaded duty roster and lay it over the engine.

   The roster of record is in the database: an administrator uploads the signed
   roster sheet from the console and every page reads the day's shifts from it.
   roster-config.js is the fallback for dates nothing has been uploaded for.

   A page uses it like this:

       RosterData.ready(dateIso).then(buildTheSheet);

   ready() resolves once that date's roster is in the engine — or after a few
   seconds, whichever comes first. Waiting forever is not an option: these
   phones are underground, and a sheet drawn from the config file beats a page
   that never draws at all. If a slow answer lands afterwards it is still
   applied, and `roster:updated` fires so a page that has not been touched yet
   can redraw itself.
   ─────────────────────────────────────────────────────────────────────────── */

(function (window, document) {
  "use strict";

  /* Pulled in one window rather than one day at a time: a roster covers months,
     the rows are tiny, and somebody flicking back over last week should not
     wait for a request per tap. */
  var BEFORE = 120;          // days of history to fetch
  var AFTER = 240;           // and how far forward
  var WAIT_MS = 6000;        // how long a page will hold off drawing

  var state = {
    source: "file",          // file | database | offline
    cells: 0,
    dates: 0,
    from: "",
    to: "",
    error: ""
  };

  var loaded = null;         // the range already applied, { from, to }
  var inflight = null;       // the request in progress, as a promise
  var want = null;           // the range that request is for

  function iso(d) {
    return d.getFullYear() + "-" +
           String(d.getMonth() + 1).padStart(2, "0") + "-" +
           String(d.getDate()).padStart(2, "0");
  }

  function addDays(dateIso, n) {
    var d = new Date((dateIso || iso(new Date())) + "T00:00:00");
    if (isNaN(d)) d = new Date();
    d.setDate(d.getDate() + n);
    return iso(d);
  }

  function windowAround(dateIso) {
    return { from: addDays(dateIso, -BEFORE), to: addDays(dateIso, AFTER) };
  }

  function covers(dateIso) {
    return !!loaded && dateIso >= loaded.from && dateIso <= loaded.to;
  }

  function signedIn() {
    return !!(window.App && App.Session && App.Session.get());
  }

  function apply(days, range) {
    var result = { cells: 0, dates: 0 };
    if (window.RosterEngine && RosterEngine.applyUploaded) {
      result = RosterEngine.applyUploaded(days || {});
    }
    loaded = range;
    state = {
      source: result.cells ? "database" : "file",
      cells: result.cells,
      dates: result.dates,
      from: range.from,
      to: range.to,
      error: ""
    };
    return state;
  }

  function fetchRange(range) {
    return App.api("/api/roster?from=" + encodeURIComponent(range.from) +
                   "&to=" + encodeURIComponent(range.to))
      .then(function (res) { return apply(res.days, range); })
      .catch(function (err) {
        /* Offline is a normal state here, not an error to shout about: the
           config file still has a roster and the page carries on with it. */
        state = {
          source: "offline", cells: 0, dates: 0,
          from: range.from, to: range.to,
          error: err && err.message ? err.message : "no connection"
        };
        return state;
      });
  }

  function load(dateIso) {
    if (!signedIn()) {
      state.source = "file";
      state.error = "not signed in";
      return Promise.resolve(state);
    }
    if (covers(dateIso) && !inflight) return Promise.resolve(state);

    if (inflight && want && dateIso >= want.from && dateIso <= want.to) {
      return inflight;                       // the request in flight covers it
    }

    var range = windowAround(dateIso);
    want = range;
    inflight = fetchRange(range).then(function (s) {
      inflight = null;
      want = null;
      return s;
    });
    return inflight;
  }

  /* Resolve when the roster is in, or when the wait is up — whichever first.
     A late answer is still applied, and announced. */
  function ready(dateIso) {
    var day = dateIso || iso(new Date());
    var settled = false;
    var real = load(day);

    return new Promise(function (resolve) {
      var timer = setTimeout(function () {
        if (settled) return;
        settled = true;
        resolve(state);                      // draw from the config for now
      }, WAIT_MS);

      real.then(function (s) {
        if (settled) {
          // too late for the first draw; tell the page in case it can redraw
          document.dispatchEvent(new CustomEvent("roster:updated", { detail: s }));
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(s);
      });
    });
  }

  function describe() {
    if (state.source === "database") {
      return "Roster from the database" +
             (state.dates ? " — " + state.dates + " days loaded" : "");
    }
    if (state.source === "offline") return "Offline — roster read from this device";
    return "Roster read from this device";
  }

  window.RosterData = {
    ready: ready,
    reload: function (dateIso) { loaded = null; return load(dateIso || iso(new Date())); },
    status: function () {
      return { source: state.source, cells: state.cells, dates: state.dates,
               from: state.from, to: state.to, error: state.error };
    },
    describe: describe,
    today: function () { return iso(new Date()); }
  };
})(window, document);
