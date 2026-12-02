// The share link (macros.html share_link): on a phone, opens the phone's own share menu with the page's
// name and address; elsewhere, copies the address and says so for a moment. A browser that can do
// neither leaves the link invisible. The first share from a page that went through is counted
// (count.js), as "share" alone: not the page, nor where it was shared to.
(function () {
  "use strict";
  var boxes = document.querySelectorAll("[data-share]");
  if (!boxes.length) return;
  // Desktop browsers have a share menu too, but people there copy and paste; it's offered on a touch screen.
  var phone = !!navigator.share && !!window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  var copy = !!(navigator.clipboard && navigator.clipboard.writeText) && window.isSecureContext;
  if (!phone && !copy) return;
  var counted = false;

  function count() {
    if (counted) return;
    counted = true;
    var e;
    try { e = new CustomEvent("publick:count", { detail: { event: "share" } }); } catch (err) { return; }
    document.dispatchEvent(e);
  }

  Array.prototype.forEach.call(boxes, function (box) {
    var button = box.querySelector(".share-button");
    var label = box.querySelector(".share-label");
    var status = box.querySelector("[role=status]");
    var title = box.getAttribute("data-title");
    var url = box.getAttribute("data-url");
    var timer;

    function show(mode) {
      box.setAttribute("data-mode", mode);
      label.textContent = box.getAttribute(mode === "share" ? "data-share-label" : "data-copy-label");
    }

    // "Link copied", or that it couldn't be, for a moment, then the link again.
    function say(state) {
      var said = box.getAttribute(state === "copied" ? "data-copied-label" : "data-failed-label");
      box.setAttribute("data-state", state);
      label.textContent = said;
      status.textContent = said;
      clearTimeout(timer);
      timer = setTimeout(function () {
        box.removeAttribute("data-state");
        show(box.getAttribute("data-mode"));
        status.textContent = "";
      }, 2500);
    }

    function copyLink() {
      navigator.clipboard.writeText(url).then(function () { say("copied"); count(); }, function () { say("failed"); });
    }

    show(phone ? "share" : "copy");
    button.addEventListener("click", function () {
      if (box.getAttribute("data-mode") !== "share") return copyLink();
      navigator.share({ title: title, url: url }).then(count, function (err) {
        // Closing the menu is an AbortError, and a tap while it's open an InvalidStateError. Anything else
        // (the browser refused) makes this a Copy link for the next tap, which can copy where this one can't.
        var name = err && err.name;
        if (name !== "AbortError" && name !== "InvalidStateError" && copy) show("copy");
      });
    });
  });
})();
