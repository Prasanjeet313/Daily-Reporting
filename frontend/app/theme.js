/* ============================================================================
   theme.js — light / dark / follow-the-device, shared by every page.

   Why a stored choice and not prefers-color-scheme alone: the handsets at the
   mine are often shared and their OS theme is whatever it shipped with, so
   "follow the device" has to be the default but cannot be the only option.
   C shift runs 22:00-06:00 and wants dark regardless of what the phone thinks;
   someone reading a sheet in daylight at the pit top wants light regardless.

   The report sheets are deliberately NOT themed. They are export artifacts —
   what html2canvas captures is what reaches management — so each sheet
   declares its own white background and dark ink and ignores the setting.
   Nothing here may change that. If you ever theme a sheet, re-run the export
   diff; the download and the WhatsApp image must not move a pixel.

   Loaded from <head> on every page, so the attribute is on <html> before the
   first paint and switching themes never flashes the other one.
   ========================================================================= */
(function () {
  "use strict";

  var KEY = "tubed_theme";
  var MODES = ["auto", "light", "dark"];
  var LABEL = { auto: "Auto", light: "Light", dark: "Dark" };
  var NEXT = { auto: "light", light: "dark", dark: "auto" };
  var HINT = {
    auto: "Appearance follows the device. Tap for light.",
    light: "Appearance is light. Tap for dark.",
    dark: "Appearance is dark. Tap to follow the device."
  };

  var ICON = {
    auto:
      '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"' +
      ' stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="8"/>' +
      '<path d="M12 4a8 8 0 0 0 0 16z" fill="currentColor" stroke="none"/></svg>',
    light:
      '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"' +
      ' stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4.2"/>' +
      '<path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2' +
      'M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M18.7 5.3l-1.4 1.4M6.7 17.3l-1.4 1.4"/></svg>',
    dark:
      '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"' +
      ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M20 14.2A8.2 8.2 0 1 1 9.8 4a6.6 6.6 0 0 0 10.2 10.2z"/></svg>'
  };

  var root = document.documentElement;
  var mode = read();

  function read() {
    try {
      var v = localStorage.getItem(KEY);
      return MODES.indexOf(v) >= 0 ? v : "auto";
    } catch (e) {
      return "auto";       /* blocked storage must not take the page down */
    }
  }

  function paint() {
    if (mode === "auto") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", mode);

    var btn = document.getElementById("t-theme-btn");
    if (!btn) return;
    btn.innerHTML = ICON[mode] + '<span class="t-themebtn__t">' + LABEL[mode] + "</span>";
    btn.setAttribute("aria-label", HINT[mode]);
    btn.setAttribute("title", HINT[mode]);
    btn.setAttribute("data-mode", mode);
  }

  /* Run now, not on DOMContentLoaded: the attribute has to be set before the
     browser paints the first frame or every load blinks white. */
  paint();

  var btn = null;

  function build() {
    btn = document.createElement("button");
    btn.type = "button";
    btn.id = "t-theme-btn";
    btn.className = "t-themebtn no-print";
    btn.addEventListener("click", function () {
      mode = NEXT[mode];
      try { localStorage.setItem(KEY, mode); } catch (e) {}
      paint();
    });
  }

  /* Injected rather than written into all seven pages: one control, one place
     to change it, and no page can fall out of step. The header is the home for
     it; a page that has none (login) or whose header is still hidden (the
     admin gate) gets it as a floating control instead. appendChild moves the
     same element, so place() can be called again after a page reveals its
     header and the button simply relocates. */
  function place() {
    if (!btn) build();

    var bars = document.querySelectorAll(".t-head__in");
    var bar = null;
    for (var i = 0; i < bars.length; i++) {
      if (bars[i].offsetParent !== null) { bar = bars[i]; break; }
    }

    if (bar) {
      btn.classList.remove("t-themebtn--float");
      if (!bar.querySelector(".t-head__grow")) {
        var grow = document.createElement("span");
        grow.className = "t-head__grow";
        bar.appendChild(grow);
      }
      /* Before the field chips, not after them: the chips already fill a phone
         row, so appending would push the toggle onto a line of its own inside
         a sticky header — vertical space the roster needs more. */
      var keys = bar.querySelector(".t-keys");
      if (keys) bar.insertBefore(btn, keys);
      else bar.appendChild(btn);
    } else if (document.body) {
      btn.classList.add("t-themebtn--float");
      document.body.appendChild(btn);
    }
    paint();
  }

  window.TubedTheme = { place: place, get: function () { return mode; } };

  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", place);
  else
    place();
})();
