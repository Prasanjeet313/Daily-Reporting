/* ───────────────────────────────────────────────────────────────────────────
   share.js — "Save & Download" and "Save & Share on WhatsApp" for every report.

   A page hands over its own renderer, not a finished canvas:

     ReportShare.save ({filename, button, capture})            → save the JPG
     ReportShare.share({filename, caption, button, capture})   → send the JPG
     ReportShare.saveDoc ({filename, button, make})            → save a PDF
     ReportShare.shareDoc({filename, caption, button, make})   → send a PDF

   `capture` returns a Promise for a canvas, `make` a Promise for a Blob. Letting
   this file call them means the button can go busy the moment it is pressed, and
   that a retry does not have to render the report a second time (see below).

   How the WhatsApp hand-off works, best path first:
     1. Phones and tablets (Android Chrome, iOS Safari) can hand a file to another
        app, so the share sheet opens with the image already attached — pick
        WhatsApp, pick the chat, send. Nothing is downloaded.
     2. Desktop browsers cannot, so the image goes to the clipboard and WhatsApp
        opens — paste it into the chat with Ctrl+V (⌘V on a Mac).
     3. If the clipboard is refused too, the image is saved and WhatsApp opens, so
        it only has to be attached.

   Safari withdraws "user activation" while the report is rendering and then
   refuses to open the share sheet. When that happens the finished image is kept
   for 90 seconds, so the second tap sends it immediately — no render, no lost
   activation. Any edit to the report throws that copy away, so a stale image can
   never be sent.
   ─────────────────────────────────────────────────────────────────────────── */

(function (window, document) {
  "use strict";

  var WA_URL = "https://wa.me/?text=";
  var HOLD_MS = 90000;

  /* A chat bubble, sized in em so it settles into any of the four toolbars. */
  var ICON =
    '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
    '<path d="M12 2.6c-5.3 0-9.6 3.8-9.6 8.5 0 2.6 1.3 5 3.5 6.6l-.85 3.4a.62.62 0 0 0 .9.69l3.63-1.95c.78.16 1.59.25 2.42.25 5.3 0 9.6-3.8 9.6-8.5S17.3 2.6 12 2.6Z"/>' +
    "</svg>";

  var CSS =
    ".wa-btn{background:#128C7E !important;color:#fff !important;" +
    "border-color:#0e6f63 !important;display:inline-flex;align-items:center;" +
    "justify-content:center;gap:7px;}" +
    ".wa-btn:hover:not(:disabled){background:#0e7268 !important;}" +
    ".wa-btn:disabled{opacity:.6;cursor:progress;}" +
    ".wa-btn svg{width:1.15em;height:1.15em;flex:0 0 auto;fill:currentColor;}" +
    ".rs-toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);" +
    "max-width:min(560px,calc(100vw - 32px));z-index:99999;box-sizing:border-box;" +
    "background:#102a3c;color:#eaf2f8;" +
    "font:600 13px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;" +
    "padding:11px 16px;border-radius:8px;box-shadow:0 6px 24px rgba(0,0,0,.28);" +
    "display:flex;align-items:center;gap:12px;}" +
    ".rs-toast a{color:#7ed9a2;text-decoration:underline;white-space:nowrap;}" +
    "@media print{.rs-toast{display:none !important;}}";

  function injectOnce() {
    if (document.getElementById("rs-style")) return;
    var s = document.createElement("style");
    s.id = "rs-style";
    s.textContent = CSS;
    (document.head || document.documentElement).appendChild(s);
  }

  function paintIcons() {
    var slots = document.querySelectorAll("[data-wa-icon]:empty");
    for (var i = 0; i < slots.length; i++) slots[i].innerHTML = ICON;
  }

  /* ── small UI bits ──────────────────────────────────────────────────────── */

  var toastTimer = null;

  function toast(message, link) {
    injectOnce();
    var box = document.getElementById("rs-toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "rs-toast";
      box.className = "rs-toast no-print";
      box.setAttribute("role", "status");
      document.body.appendChild(box);
    }
    box.textContent = "";
    var text = document.createElement("span");
    text.textContent = message;
    box.appendChild(text);
    if (link) {
      var a = document.createElement("a");
      a.href = link;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = "Open WhatsApp";
      box.appendChild(a);
    }
    box.style.display = "flex";
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { box.style.display = "none"; },
                            link ? 15000 : 6000);
  }

  function busy(button, label) {
    if (!button) return function () {};
    var was = button.innerHTML;
    var wasDisabled = button.disabled;
    button.disabled = true;
    button.innerHTML = label;
    return function () {
      button.disabled = wasDisabled;
      button.innerHTML = was;
      paintIcons();
    };
  }

  /* ── files ──────────────────────────────────────────────────────────────── */

  function canvasToBlob(canvas, type, quality) {
    return new Promise(function (resolve, reject) {
      if (canvas.toBlob) {
        canvas.toBlob(function (blob) {
          if (blob) resolve(blob);
          else reject(new Error("the browser produced an empty image"));
        }, type, quality);
        return;
      }
      try {                                  // very old browsers
        var parts = canvas.toDataURL(type, quality).split(",");
        var bin = atob(parts[1]);
        var bytes = new Uint8Array(bin.length);
        for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        resolve(new Blob([bytes], { type: type }));
      } catch (err) { reject(err); }
    });
  }

  function saveFile(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 10000);
  }

  function asFile(blob, filename, type) {
    try {
      return new File([blob], filename, { type: type || blob.type });
    } catch (err) {                          // Safari < 14 has no File constructor
      try { blob.name = filename; } catch (e2) {}
      return blob;
    }
  }

  function canShareFile(file) {
    try {
      return !!(navigator.share && navigator.canShare &&
                navigator.canShare({ files: [file] }));
    } catch (err) {
      return false;
    }
  }

  function openWhatsApp(caption) {
    var url = WA_URL + encodeURIComponent(caption || "");
    var win = window.open(url, "_blank", "noopener");
    return win ? null : url;                 // the url back means a blocker ate it
  }

  function message(err) {
    return (err && (err.message || err.name)) || String(err);
  }

  /* ── the image we may re-send without rendering again ───────────────────── */

  var held = null;                           // {key, file, png, at}
  var watching = false;

  function dropHeld() { held = null; }

  function hold(key, file, png) {
    held = { key: key, file: file, png: png, at: Date.now() };
    if (watching) return;
    watching = true;
    ["input", "change", "keyup"].forEach(function (evt) {
      document.addEventListener(evt, dropHeld, true);
    });
  }

  function takeHeld(key) {
    if (held && held.key === key && Date.now() - held.at < HOLD_MS) return held;
    return null;
  }

  /* ── handing the file over ──────────────────────────────────────────────── */

  function handOff(file, o, png) {
    var key = o.filename + "|" + (o.caption || "");

    if (canShareFile(file)) {
      return navigator.share({
        files: [file],
        title: o.caption || o.filename,
        text: o.caption || ""
      }).then(function () {
        dropHeld();
        toast("Sent to WhatsApp.");
      }).catch(function (err) {
        var name = (err && err.name) || "";
        if (name === "AbortError") return;           // they changed their mind
        if (name === "NotAllowedError") {            // activation expired
          hold(key, file, png);
          toast("Report is ready — press “Share on WhatsApp” once more to send it.");
          return;
        }
        return viaClipboard(file, o, png);
      });
    }
    return viaClipboard(file, o, png);
  }

  function viaClipboard(file, o, png) {
    var usable = png && window.ClipboardItem && navigator.clipboard &&
                 navigator.clipboard.write;
    if (!usable) return Promise.resolve(viaDownload(file, o));

    return navigator.clipboard.write([
      new window.ClipboardItem({ "image/png": png })
    ]).then(function () {
      dropHeld();
      var blocked = openWhatsApp(o.caption);
      toast("Report copied — open the chat and press Ctrl+V (⌘V on a Mac) to send it.",
            blocked);
    }).catch(function () {
      return viaDownload(file, o);
    });
  }

  function viaDownload(file, o) {
    dropHeld();
    saveFile(file, o.filename);
    var blocked = openWhatsApp(o.caption);
    toast("This browser cannot pass the file to WhatsApp, so it was saved — " +
          "attach “" + o.filename + "” in the chat.", blocked);
  }

  /* ── what the report pages call ─────────────────────────────────────────── */

  function render(o) {
    return Promise.resolve().then(function () { return o.capture(); });
  }

  function save(o) {
    var done = busy(o.button, "Saving…");
    return render(o)
      .then(function (canvas) {
        return canvasToBlob(canvas, "image/jpeg", o.quality || 0.95);
      })
      .then(function (blob) {
        saveFile(blob, o.filename);
        toast("Saved " + o.filename + " to your downloads.");
      })
      .catch(function (err) {
        toast("Could not create the image: " + message(err));
      })
      .then(done, done);
  }

  function share(o) {
    var key = o.filename + "|" + (o.caption || "");
    var ready = takeHeld(key);
    // Straight through on a retry: no await before share(), so the tap still counts.
    if (ready) return Promise.resolve(handOff(ready.file, o, ready.png));

    var done = busy(o.button, "Preparing…");
    return render(o)
      .then(function (canvas) {
        return canvasToBlob(canvas, "image/jpeg", o.quality || 0.95)
          .then(function (jpeg) {
            // PNG as well — the clipboard route accepts nothing else.
            return canvasToBlob(canvas, "image/png")
              .catch(function () { return null; })
              .then(function (png) {
                return handOff(asFile(jpeg, o.filename, "image/jpeg"), o, png);
              });
          });
      })
      .catch(function (err) {
        toast("Could not create the image: " + message(err));
      })
      .then(done, done);
  }

  function saveDoc(o) {
    var done = busy(o.button, "Preparing…");
    return Promise.resolve().then(function () { return o.make(); })
      .then(function (blob) {
        saveFile(blob, o.filename);
        toast("Saved " + o.filename + " to your downloads.");
      })
      .catch(function (err) {
        toast("Could not create the file: " + message(err));
      })
      .then(done, done);
  }

  function shareDoc(o) {
    var key = o.filename + "|" + (o.caption || "");
    var ready = takeHeld(key);
    if (ready) return Promise.resolve(handOff(ready.file, o, null));

    var done = busy(o.button, "Preparing…");
    return Promise.resolve().then(function () { return o.make(); })
      .then(function (blob) {
        return handOff(asFile(blob, o.filename), o, null);
      })
      .catch(function (err) {
        toast("Could not create the file: " + message(err));
      })
      .then(done, done);
  }

  /* True when this browser can hand a file to another app, so a page can word a
     hint honestly without having rendered anything yet. */
  function sheetAvailable() {
    try {
      return canShareFile(
        asFile(new Blob(["x"], { type: "image/jpeg" }), "probe.jpg", "image/jpeg"));
    } catch (err) {
      return false;
    }
  }

  window.ReportShare = {
    save: save,
    share: share,
    saveDoc: saveDoc,
    shareDoc: shareDoc,
    canvasToBlob: canvasToBlob,
    sheetAvailable: sheetAvailable,
    toast: toast,
    icon: ICON
  };

  injectOnce();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", paintIcons);
  } else {
    paintIcons();
  }
})(window, document);
