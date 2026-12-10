// SES's bounce and complaint events, as EventBridge delivers them to the forms' function (forms-lambda.mjs): each
// address that bounced for good (a Permanent bounce) or complained is never emailed again by what sent it. The
// email's SES tags (sesInput() in forms.mjs) say what that was:
//
//   kind alert or alerts-confirm   the reader's alerts stop, in every town, and everything about them is deleted
//                                  (store.forget), as SES's suppression list stops every email to them anyway.
//   kind digest or digest-confirm  the address is marked suppressed on its list (the tag list), so the digest's
//                                  sender skips it and its signup sends it nothing.
//
// A transient bounce (a full mailbox, a server down) changes nothing: SES tries it again itself. An event for an
// email without those tags is logged and left. SES's own suppression list, which the configuration set adds these
// addresses to, keeps any other sender from reaching them.
//
// The logs never hold an address: they count. A failure throws, after a "FAILED" line: Lambda tries the event
// twice more, and then sends it to the function's on-failure destination, a queue kept for that (an event's changes
// can be made twice).

const KINDS = { alert: "alerts", "alerts-confirm": "alerts", digest: "digest", "digest-confirm": "digest" };
// A list's name ("<town>-<lang>", tagName() in worker/digest.js), as a key: lowercase letters, digits and hyphens.
const LIST = /^[a-z0-9](?:[a-z0-9-]{0,126}[a-z0-9])?$/;

// What an event asks: {type, kind, list, emails}, or null for one that changes nothing.
export function readEvent(event) {
  const detail = event?.detail || {};
  const type = detail.eventType || { "Email Bounced": "Bounce", "Email Complaint Received": "Complaint" }[event?.["detail-type"]];
  let recipients;
  if (type === "Bounce") {
    if (detail.bounce?.bounceType !== "Permanent") return null;
    recipients = detail.bounce.bouncedRecipients;
  } else if (type === "Complaint") {
    recipients = detail.complaint?.complainedRecipients;
  } else {
    return null;
  }
  const tags = detail.mail?.tags || {};
  const emails = [...new Set((recipients || []).map((r) => String(r?.emailAddress || "").trim().toLowerCase()).filter(Boolean))];
  return { type, kind: tags.kind?.[0] || "", list: tags.list?.[0] || "", emails };
}

export function makeEvents({ store, log = console.error }) {
  return async function events(event) {
    const read = readEvent(event);
    if (!read || !read.emails.length) return { done: 0 };
    const what = KINDS[read.kind];
    if (!what || (what === "digest" && !LIST.test(read.list))) {
      log(`SES ${read.type} for an email without the forms' tags (kind "${read.kind}"): ${read.emails.length} addresses left`);
      return { done: 0 };
    }
    try {
      for (const email of read.emails) {
        if (what === "alerts") await store.forget(email);
        else await store.suppressSubscriber(read.list, email);
      }
    } catch (error) {
      log(`FAILED SES ${read.type} for ${read.kind}: ${error?.name || "Error"}`);
      throw error;
    }
    log(`SES ${read.type} for ${read.kind}${what === "digest" ? ` on ${read.list}` : ""}: ${read.emails.length} addresses won't be emailed again`);
    return { done: read.emails.length };
  };
}
