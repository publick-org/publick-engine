// The day's date in the strip at the top of every page (base.html), such as "Monday, December 7, 2026", in the
// page's language and the town's time zone (data-timezone), whatever the reader's own: a <time> in the strip's <span>. Written here rather than
// into the page when it's built, so a page's bytes change only when what it says does. Without this script, or a
// browser that can't name the time zone, the strip has no date.
(function () {
  "use strict";
  var strip = document.querySelector(".topline-date[data-timezone]");
  if (!strip || !window.Intl) return;
  var zone = strip.getAttribute("data-timezone");
  var now = new Date();
  try {
    var parts = {};
    new Intl.DateTimeFormat("en-US", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(now).forEach(function (p) { parts[p.type] = p.value; });
    var text = new Intl.DateTimeFormat(document.documentElement.lang || "en",
      { timeZone: zone, weekday: "long", year: "numeric", month: "long", day: "numeric" }).format(now);
    var time = document.createElement("time");
    time.setAttribute("datetime", parts.year + "-" + parts.month + "-" + parts.day);
    time.textContent = text;
    strip.appendChild(time);
  } catch (e) {
    // An unknown time zone: no date, rather than the reader's own day.
  }
})();
