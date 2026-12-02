// The share link (macros.html share_link): on a phone, opens the phone's own share menu with the page's
// name and address; elsewhere, copies the address and says so for a moment. A browser that can do
// neither keeps the link hidden. A share that went through is counted (count.js), without where to.
(function () {
  "use strict";
  var boxes = document.querySelectorAll("[data-share]");
  if (!boxes.length) return;
  // Desktop browsers have a share menu too, but people there copy and paste; it's offered on a touch screen.
  var phone = !!navigator.share && !!window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  var copy = !!(navigator.clipboard && navigator.clipboard.writeText) && window.isSecureContext;
  if (!phone && !copy) return;

  function counted() {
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

    function copyLink() {
      navigator.clipboard.writeText(url).then(function () {
        var said = box.getAttribute("data-copied-label");
        box.setAttribute("data-state", "copied");
        label.textContent = said;
        status.textContent = said;
        clearTimeout(timer);
        timer = setTimeout(function () {
          box.removeAttribute("data-state");
          show(box.getAttribute("data-mode"));
          status.textContent = "";
        }, 2500);
        counted();
      }, function () {});
    }

    show(phone ? "share" : "copy");
    box.hidden = false;
    button.addEventListener("click", function () {
      if (box.getAttribute("data-mode") !== "share") return copyLink();
      navigator.share({ title: title, url: url }).then(counted, function (err) {
        // Closing the menu is an AbortError; anything else (the browser refused) falls back to copying.
        if (err && err.name !== "AbortError" && copy) copyLink();
      });
    });
  });
})();
