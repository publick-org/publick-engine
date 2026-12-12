// The weekly digest's confirm and unsubscribe pages (site/templates/digest_answer.html): the token from the email's
// link is posted to the forms' function (worker/edge/forms.mjs), which answers in JSON. Confirming, or leaving,
// takes a press of the button, so a mail scanner opening the link does nothing. Confirming posts ?t= as the form's
// field t; leaving posts to the same address the email's one-click unsubscribe does, with the link's ?m= and ?l=.
(function () {
  "use strict";
  var root = document.getElementById("digest-answer");
  if (!root || !window.fetch) return;
  var strings = JSON.parse(root.getAttribute("data-strings") || "{}");
  var status = document.getElementById("digest-answer-status");
  var form = document.getElementById("digest-answer-form");
  var params = new URLSearchParams(window.location.search);
  var confirming = root.getAttribute("data-page") === "confirm";
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var request = confirming
      ? fetch("/digest/confirm", { method: "POST", body: new URLSearchParams({ t: params.get("t") || "" }) })
      : fetch("/digest/unsubscribe?" + new URLSearchParams({ m: params.get("m") || "", l: params.get("l") || "" }),
          { method: "POST", body: new URLSearchParams({ "List-Unsubscribe": "One-Click" }) });
    request.then(function (r) {
      return r.json().catch(function () { return { ok: r.ok }; }).then(function (body) {
        if (body.ok) { form.hidden = true; status.textContent = strings[confirming ? "confirmed" : "unsubscribed"]; }
        else status.textContent = strings[r.status === 404 || r.status === 400 ? "not_found" : "failed"];
      });
    }).catch(function () { status.textContent = strings.failed; });
  });
})();
