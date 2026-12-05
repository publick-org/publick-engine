// The Decisions page's topic filter: only the decisions on one topic, leaving out a month with none and opening a
// folded month that has one. Without this script the filter stays hidden and every decision is shown.
(function () {
  "use strict";
  var bar = document.querySelector(".topic-filter");
  if (!bar) return;
  var buttons = Array.prototype.slice.call(bar.querySelectorAll("button[data-topic]"));
  var each = function (selector, root, fn) { Array.prototype.forEach.call((root || document).querySelectorAll(selector), fn); };
  var note = document.querySelector(".topic-note");
  var none = document.querySelector(".topic-none");
  var heading = document.getElementById("earlier");

  function show(topic) {
    buttons.forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-topic") === topic)); });
    var any = false, earlier = false;
    each(".decision-month", null, function (month) {
      var has = false;
      each(".decision-feed > li", month, function (row) {
        row.hidden = !!topic && row.getAttribute("data-topic") !== topic;
        if (!row.hidden) has = true;
      });
      month.hidden = !has;
      var fold = month.querySelector("details.month-fold");
      if (fold && has) {
        earlier = true;
        if (topic) fold.open = true;
      }
      if (has) any = true;
    });
    // "Earlier months" goes with the folded months it's over.
    if (heading) heading.hidden = !earlier;
    if (note) note.hidden = !topic;
    if (none) none.hidden = any;
  }

  buttons.forEach(function (b) {
    b.addEventListener("click", function () { show(b.getAttribute("data-topic")); });
  });
  bar.hidden = false;
})();
