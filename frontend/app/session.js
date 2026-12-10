/* =====================================================================
   session.js — sign-in state, API client and the page guard.

   Every page includes this one script. The attributes on the tag say what
   the page needs:

     <script src="app/session.js" data-guard="off"></script>            login pages
     <script src="app/session.js" data-role="admin"></script>           admin console
     <script src="app/session.js" data-feature="attendance"></script>   a report page
     <script src="app/session.js"></script>                             signed in, any feature

   ===================================================================== */
(function () {
  "use strict";

  /* ── 1. Where is the API?  ──────────────────────────────────────────
     Set this to your Render URL after deploying the backend. It can also
     be overridden in a browser console for testing:
         localStorage.setItem('api_base', 'https://my-api.onrender.com')   */
  var DEFAULT_API_BASE = "https://tubed-reporting-api.onrender.com";

  function apiBase() {
    var override = null;
    try { override = localStorage.getItem("api_base"); } catch (e) {}
    if (override) return override.replace(/\/+$/, "");
    var host = location.hostname;
    if (host === "localhost" || host === "127.0.0.1" || host === "") {
      return "http://localhost:8000";
    }
    /* Served through an ngrok tunnel, which is how a real payment gets tested:
       Razorpay's live checkout will not run on an http page. scripts/dev_server.py
       puts the API behind the same port, so the API is on this very origin — and
       it has to be, because an https page (or a phone) cannot reach 127.0.0.1. */
    if (/\.ngrok(-free)?\.(app|io|dev)$/.test(host)) return "";
    return DEFAULT_API_BASE.replace(/\/+$/, "");
  }

  /* ── 2. Session storage ─────────────────────────────────────────── */
  var KEY = "tubed_session";

  var Session = {
    get: function () {
      try { return JSON.parse(localStorage.getItem(KEY) || "null"); }
      catch (e) { return null; }
    },
    set: function (data) {
      try { localStorage.setItem(KEY, JSON.stringify(data)); } catch (e) {}
      return data;
    },
    clear: function () {
      try { localStorage.removeItem(KEY); } catch (e) {}
    },
    token: function () {
      var s = Session.get();
      return s && s.token ? s.token : null;
    },
    user: function () {
      var s = Session.get();
      return s ? s.user : null;
    },
    org: function () {
      var s = Session.get();
      return s ? s.organisation : null;
    },
    isAdmin: function () {
      var u = Session.user();
      return !!u && u.role === "admin";
    }
  };

  /* ── 3. API client ──────────────────────────────────────────────── */
  function api(path, options) {
    options = options || {};
    var headers = { "Content-Type": "application/json" };
    var token = Session.token();
    if (token && options.auth !== false) headers.Authorization = "Bearer " + token;

    return fetch(apiBase() + path, {
      method: options.method || "GET",
      headers: headers,
      body: options.body ? JSON.stringify(options.body) : undefined
    }).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
        if (!res.ok) {
          var msg = data.detail || data.message || ("Request failed (" + res.status + ")");
          if (typeof msg !== "string") msg = JSON.stringify(msg);
          var err = new Error(msg);
          err.status = res.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    }, function () {
      var err = new Error(
        "Cannot reach the server. Check your connection — if the API is on " +
        "Render's free tier it may take up to a minute to wake up."
      );
      err.status = 0;
      throw err;
    });
  }

  /* ── 4. Sign-in helpers ─────────────────────────────────────────── */
  function login(orgCode, username, password) {
    return api("/api/auth/login", {
      method: "POST", auth: false,
      body: { org_code: orgCode, username: username, password: password }
    }).then(Session.set);
  }

  function registerOrganisation(payload) {
    return api("/api/auth/register", { method: "POST", auth: false, body: payload })
      .then(Session.set);
  }

  function logout(to) {
    Session.clear();
    location.href = to || "login.html";
  }

  /* ── 5. The bar that shows who is signed in ─────────────────────── */
  function mountBar(access) {
    if (document.getElementById("app-session-bar")) return;
    var s = Session.get();
    if (!s) return;

    var css = document.createElement("style");
    css.textContent =
      "#app-session-bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;" +
      "background:#111827;color:#e5e7eb;font:500 12.5px/1.4 'Segoe UI',system-ui,sans-serif;" +
      "padding:7px 14px}" +
      "#app-session-bar a{color:#93c5fd;text-decoration:none}" +
      "#app-session-bar .sb-org{font-weight:700;color:#fff}" +
      "#app-session-bar .sb-right{margin-left:auto;display:flex;align-items:center;gap:10px}" +
      "#app-session-bar .sb-warn{background:#7c2d12;color:#fed7aa;padding:2px 8px;border-radius:3px}" +
      "#app-session-bar button{background:#374151;color:#e5e7eb;border:none;border-radius:4px;" +
      "padding:5px 11px;font:inherit;cursor:pointer}" +
      "#app-session-bar button:hover{background:#4b5563}" +
      "@media print{#app-session-bar{display:none !important}}";
    document.head.appendChild(css);

    var warn = "";
    if (access && !access.active) {
      warn = '<span class="sb-warn">Subscription expired</span>';
    } else if (access && access.reason === "trial") {
      warn = '<span class="sb-warn">Trial · ' + access.days_left + ' days left</span>';
    }

    var bar = document.createElement("div");
    bar.id = "app-session-bar";
    bar.className = "no-print";
    bar.innerHTML =
      '<span class="sb-org">' + esc(s.organisation ? s.organisation.name : "") + "</span>" +
      "<span>" + esc(s.user.full_name || s.user.username) + "</span>" + warn +
      '<span class="sb-right">' +
      (location.pathname.indexOf("index.html") < 0 && location.pathname !== "/"
        ? '<a href="index.html">All reports</a>' : "") +
      "<button type=\"button\" id=\"app-signout\">Sign out</button></span>";
    document.body.insertBefore(bar, document.body.firstChild);
    document.getElementById("app-signout").onclick = function () { logout(); };
  }

  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  /* ── 6. The lock screen for no subscription / no permission ─────── */
  function blockPage(title, message, action) {
    document.body.innerHTML =
      '<div style="min-height:100vh;display:flex;align-items:center;justify-content:center;' +
      'background:#eef2f7;font-family:Segoe UI,system-ui,sans-serif;padding:24px">' +
      '<div style="background:#fff;border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.12);' +
      'max-width:460px;padding:30px 32px;text-align:center">' +
      '<div style="font-size:34px">🔒</div>' +
      '<h2 style="margin:12px 0 8px;color:#14243d;font-size:20px">' + esc(title) + "</h2>" +
      '<p style="margin:0 0 20px;color:#52616f;font-size:14px;line-height:1.6">' + esc(message) + "</p>" +
      (action || "") +
      "</div></div>";
  }

  /* ── 7. Guard ───────────────────────────────────────────────────── */
  var tag = document.currentScript || (function () {
    var all = document.getElementsByTagName("script");
    return all[all.length - 1];
  })();
  var needFeature = tag ? tag.getAttribute("data-feature") : null;
  var needRole = tag ? tag.getAttribute("data-role") : null;
  var guardOff = tag && tag.getAttribute("data-guard") === "off";

  function startGuard() {
    if (guardOff) return;

    var s = Session.get();
    var loginPage = needRole === "admin" ? "admin.html" : "login.html";
    if (!s || !s.token) {
      location.replace(loginPage + "?next=" + encodeURIComponent(
        location.pathname.split("/").pop() + location.search));
      return;
    }
    if (needRole === "admin" && !Session.isAdmin()) {
      location.replace("index.html");
      return;
    }

    // verify with the server: catches a disabled account, an expired
    // subscription, or a feature the admin has since withdrawn
    api("/api/features").then(function (data) {
      var fresh = Session.get();
      fresh.access = data.access;
      Session.set(fresh);

      if (!data.access.active) {
        mountBar(data.access);
        blockPage(
          "Subscription expired",
          "This organisation's subscription has ended. Ask your administrator " +
          "to renew it, then sign in again.",
          '<a href="index.html" style="display:inline-block;background:#14243d;color:#fff;' +
          'padding:10px 18px;border-radius:6px;text-decoration:none;font-weight:600">Back</a>'
        );
        return;
      }
      if (needFeature) {
        var granted = (data.features || []).some(function (f) {
          return f.key === needFeature && f.granted;
        });
        if (!granted) {
          blockPage(
            "No access to this report",
            "Your account has not been given access to this report. " +
            "Your administrator can enable it for you.",
            '<a href="index.html" style="display:inline-block;background:#14243d;color:#fff;' +
            'padding:10px 18px;border-radius:6px;text-decoration:none;font-weight:600">Back to reports</a>'
          );
          return;
        }
      }
      mountBar(data.access);
      document.dispatchEvent(new CustomEvent("session:ready", { detail: data }));
    }).catch(function (err) {
      if (err.status === 401 || err.status === 403) {
        Session.clear();
        location.replace(loginPage + "?expired=1");
      } else {
        mountBar(null);
        document.dispatchEvent(new CustomEvent("session:offline", { detail: err }));
      }
    });
  }

  window.App = {
    apiBase: apiBase,
    api: api,
    Session: Session,
    login: login,
    registerOrganisation: registerOrganisation,
    logout: logout,
    esc: esc,
    blockPage: blockPage
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startGuard);
  } else {
    startGuard();
  }
})();
