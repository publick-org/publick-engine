// The weekly digest's sender on AWS: each town's newest issue (pipeline/digest.py), from its site's digest feed in
// the sites bucket, emailed with Amazon SES to its list's confirmed addresses (forms-store.mjs), as worker/digest.js
// sends it through Buttondown. It runs in the digest's Lambda function (forms-lambda.mjs digest).
//
// Planning: on each DIGEST_SCHEDULE run (every hour of Sunday and Monday, UTC, as DIGEST_CRON), plan() lists the
// sites in the bucket (sites/<host>/), keeps those that are one name under SITES_DOMAIN, and puts one message
// for each on the digest's queue, {host, at}, at the run's time. It reads no town's files: each town is its
// message's own work, so a run's work doesn't grow with the towns, only its messages do.
//
// Sending a town (sendTown, each message): its manifest, then its digest's feed. Its newest issue is sent once its
// date has passed (Sunday at 7 AM, the town's time), within SEND_WINDOW_HOURS; not late, nor twice. A town whose
// newest issue is still last week's at this week's last try is a failure, as is an issue not sent in its window,
// said in the hour after it (worker/digest.js sendTown, whose checks these are). A failure is logged with a line
// that starts "FAILED", which the infrastructure's alarm counts; the next run tries the town again.
//
// Each list's send is recorded in the sends table ("digest#<list>": its week and state, forms-store.mjs), and each
// email in the deliveries table before it's sent, so an address gets each issue once, whatever is tried again. A
// send is paced to DIGEST_SEND_RATE emails a second, and one with less than RESERVE_MS of the function's time left
// puts the rest on the queue ({host, at, week, cursor, count, failed}) and stops: a list of any length is sent in
// as many invocations as it takes. Emails SES doesn't take are tried again by the next run; an address SES refuses
// (its suppression list) is marked suppressed on its list.
//
// Each email is the issue's HTML with the subscription's own unsubscribe page in place of UNSUBSCRIBE_TAG, a
// one-click unsubscribe (RFC 8058) to DIGEST_UNSUBSCRIBE_PATH, both by its digestToken(), and a short text part.
// Its SES tags are kind "digest" and its list, so a bounce or complaint suppresses it (forms-events.mjs).
//
// Switch: nothing is sent or recorded unless DIGEST_SEND is "on". Otherwise each due town logs what it would send
// to how many, so the sender can run beside Buttondown's until its subscribers are moved.
//
// Testing: test({host, to}) sends a town's newest issue at once to the addresses given (at most TEST_MAX) and to
// no subscriber, its subject starting TEST_PREFIX, whatever DIGEST_SEND says.
//
// makeDigestSender({ env, store, getObject, listHosts, sendEmail, enqueue, now, log, sleep }) takes the
// environment (SITES_DOMAIN, DIGEST_FROM, DIGEST_TOKEN_SECRET, DIGEST_SEND, optionally DIGEST_SEND_RATE and
// SES_CONFIGURATION_SET), the store (forms-store.mjs), the sites bucket's reader (s3.mjs), listHosts() (the
// hostnames with a folder under sites/), SES's SendEmail, enqueue(bodies) (puts up to QUEUE_BATCH messages on the
// digest's queue, and throws if any isn't), the clock, the log and a wait.
import { sender } from "../alerts.js";
import { blobPrefix } from "../blobs.js";
import { EMAIL, SEND_WINDOW_HOURS, TEST_PREFIX, UNSUBSCRIBE_TAG, issueWeek, newestIssue, tagName, townOf } from "../digest.js";
import { FORMAT } from "../sites.js";
import { DIGEST_UNSUBSCRIBE_PATH, LABEL, digestToken, escapeHtml, pool, quiet, recipientRefused, sesInput } from "./forms.mjs";
import { epoch } from "./forms-store.mjs";

// EventBridge's form of DIGEST_CRON (worker/digest.js): 35 minutes past every hour of Sunday and Monday, UTC.
export const DIGEST_SCHEDULE = "cron(35 * ? * SUN,MON *)";
// The most messages one request puts on the queue (SQS's limit for SendMessageBatch), and requests at once.
export const QUEUE_BATCH = 10;
const QUEUEING = 8;
// A town's message this long after its run isn't sent from: the next run puts its own.
const STALE_MINUTES = 45;
// A send that hasn't gone on for this long is taken to have stopped, and the next run takes it up.
const SENDING_STALE_MINUTES = 30;
// Addresses read from the list at once.
const PAGE = 100;
// Emails a second, unless DIGEST_SEND_RATE says otherwise: within SES's sending rate, with the other emails.
const DEFAULT_RATE = 10;
// The function's time left at which a send puts the rest on the queue.
export const RESERVE_MS = 60_000;
const DELIVERIES_KEEP_DAYS = 30;
const DAY = 86_400;
const HOUR_MS = 3_600_000;
export const TEST_MAX = 5;
const DIGEST_FEED = "digest/feed.xml";
// The digest's one language for now (LANGUAGES in worker/digest.js): every list is "<town>-en".
const LANG = "en";

// The email for one address: {from, to, subject, text, html, unsubscribe, tags}.
export function digestEmail(issue, host, list, email, from, secret) {
  const token = digestToken(secret, list, email);
  const query = new URLSearchParams({ m: token, l: list }).toString();
  const page = `https://${host}/digest/unsubscribe/?${query}`;
  return {
    from, to: email, subject: issue.subject,
    html: issue.body.split(UNSUBSCRIBE_TAG).join(escapeHtml(page)),
    text: `${issue.subject}\n\nRead it on the site: ${issue.link}\n\nUnsubscribe: ${page}`,
    unsubscribe: `https://${host}${DIGEST_UNSUBSCRIBE_PATH}?${query}`,
    tags: { kind: "digest", list },
  };
}

export function makeDigestSender({
  env, store, getObject, listHosts, sendEmail, enqueue,
  now = () => new Date(), log = console.error, sleep = (ms) => new Promise((done) => setTimeout(done, ms)),
}) {
  const on = String(env.DIGEST_SEND || "").toLowerCase() === "on";
  const rate = Math.max(1, Math.floor(Number(env.DIGEST_SEND_RATE) || DEFAULT_RATE));

  // ---- Planning --------------------------------------------------------------

  async function plan(at = now()) {
    const domain = String(env.SITES_DOMAIN || "").toLowerCase();
    if (!domain) throw new Error("SITES_DOMAIN isn't set");
    const hosts = [...new Set((await listHosts()).map((host) => host.toLowerCase()))]
      .filter((host) => host.endsWith(`.${domain}`) && LABEL.test(host.slice(0, -domain.length - 1)));
    const batches = [];
    for (let i = 0; i < hosts.length; i += QUEUE_BATCH) batches.push(hosts.slice(i, i + QUEUE_BATCH));
    const notQueued = [];
    await pool(batches, QUEUEING, async (batch) => {
      try {
        await enqueue(batch.map((host) => ({ host, at: at.toISOString() })));
      } catch (error) {
        notQueued.push(...batch);
        log(`FAILED Digest: ${batch.join(", ")} not put on the queue: ${quiet(error?.message || error)}`);
      }
    });
    log(`Digest: ${hosts.length - notQueued.length} of ${hosts.length} sites put on the queue`);
    return { queued: hosts.length - notQueued.length, failed: notQueued.length };
  }

  // ---- A town's issue ------------------------------------------------------------

  // The town's newest issue ({site, subject, link, due, body}), or {done} for a town with none.
  async function issueOf(host) {
    const text = await getObject(`sites/${host}/current.json`);
    if (text === null) return { done: "no_site" };
    const manifest = JSON.parse(text);
    if (manifest.format !== FORMAT) throw new Error(`manifest format ${manifest.format}, this reads ${FORMAT}`);
    const entry = manifest.files?.[DIGEST_FEED];
    if (!entry) return { done: "no_digest" };
    const feed = await getObject(`${blobPrefix(manifest, host)}${entry.blob}`);
    if (feed === null) throw new Error("its digest feed's file isn't in the bucket");
    const issue = newestIssue(feed);
    if (!issue || Number.isNaN(issue.due.getTime())) return { done: "no_issue" };
    if (!issue.body.includes(UNSUBSCRIBE_TAG)) throw new Error(`the issue has no unsubscribe link (${UNSUBSCRIBE_TAG})`);
    return { issue };
  }

  function senderOf(issue, host) {
    if (!env.DIGEST_FROM || !env.DIGEST_TOKEN_SECRET) throw new Error("DIGEST_FROM or DIGEST_TOKEN_SECRET isn't set");
    return sender({ ALERTS_FROM: env.DIGEST_FROM }, issue.site, townOf(host));
  }

  // Sends emails, at most `rate` a second: what became of each, in their order ("sent", "had", "inactive", "failed").
  async function paced(items, work) {
    const results = [];
    for (let i = 0; i < items.length; i += rate) {
      const started = Date.now();
      results.push(...(await Promise.all(items.slice(i, i + rate).map(work))));
      const wait = 1000 - (Date.now() - started);
      if (wait > 0) await sleep(wait);
    }
    return results;
  }

  // ---- Sending a town ---------------------------------------------------------------

  async function sendTown(message, remaining = () => Infinity) {
    const host = String(message?.host || "").toLowerCase();
    const domain = String(env.SITES_DOMAIN || "").toLowerCase();
    if (!domain || !host.endsWith(`.${domain}`) || !LABEL.test(host.slice(0, -domain.length - 1))) {
      log(`FAILED Digest: a message for "${quiet(host).slice(0, 100)}", not a site`);
      return { host, done: "not_a_site" };
    }
    try {
      const result = await send(host, message, remaining);
      log(`Digest ${host}: ${result.done}${result.subject ? ` (${result.subject})` : ""}${"count" in result ? `, ${result.count} emails` : ""}`);
      return { host, ...result };
    } catch (error) {
      log(`FAILED Digest ${host}: ${quiet(error?.message || error)}`);
      return { host, done: "failed" };
    }
  }

  async function send(host, message, remaining) {
    const started = now();
    const runAt = new Date(message.at);
    const continuing = Boolean(message.week);
    if (Number.isNaN(runAt.getTime())) throw new Error("its message has no run time");
    if (!continuing && started - runAt >= STALE_MINUTES * 60_000) return { done: "stale" };
    const read = await issueOf(host);
    if (!read.issue) return read;
    const { issue } = read;
    const list = tagName(townOf(host), LANG);
    const week = issueWeek(issue);
    const late = started - issue.due;
    const window = SEND_WINDOW_HOURS * HOUR_MS;
    if (continuing) {
      // Another week's issue has come since this send started: it's that one's to send.
      if (message.week !== week) return { done: "superseded" };
      if (!on) return { done: "off" };
      if (!(await store.digestSendIs(list, week, "sending", started.toISOString(), message.count || 0))) return { done: "superseded" };
      return sendList(host, issue, list, week, message.cursor || null, message, remaining);
    }
    // The newest issue is last week's at this week's last try: this week's never came (worker/digest.js sendTown).
    const sinceNext = late - 7 * 24 * HOUR_MS;
    if (sinceNext >= window - HOUR_MS && sinceNext < window) {
      throw new Error(`this week's issue isn't in its feed by its last try (the newest is "${issue.subject}"), so this `
        + "week isn't sent: the town's Saturday and Sunday builds may not have published, or the week had no meetings and no new minutes");
    }
    if (late < 0 || late >= window + HOUR_MS) return { done: "not_due", subject: issue.subject };
    if (!on) {
      if (late > window) return { done: "not_due", subject: issue.subject };
      let count = 0, cursor = null;
      do {
        const page = await store.confirmedSubscribers(list, { limit: PAGE, cursor });
        count += page.emails.length;
        cursor = page.cursor;
      } while (cursor);
      return { done: "would_send", subject: issue.subject, count };
    }
    const record = await store.digestSend(list);
    if (record?.week === week && record.state === "sent") return { done: "already_sent", subject: issue.subject };
    if (late > window) {
      throw new Error(`this week's issue ("${issue.subject}") wasn't sent within ${SEND_WINDOW_HOURS} hours of its time, `
        + "so the rest isn't sent: it came late (the town's Saturday and Sunday builds were late or failed), or each try failed");
    }
    const stale = new Date(started - SENDING_STALE_MINUTES * 60_000).toISOString();
    if (!(await store.startDigestSend(list, week, started.toISOString(), stale))) return { done: "in_progress", subject: issue.subject };
    return sendList(host, issue, list, week, null, { at: message.at, count: 0, failed: 0 }, remaining);
  }

  // Sends a list the issue from the page at `cursor` on, as far as the function's time allows.
  async function sendList(host, issue, list, week, cursor, message, remaining) {
    const from = senderOf(issue, host);
    const keepUntil = epoch(now()) + DELIVERIES_KEEP_DAYS * DAY;
    let count = Number(message.count) || 0;
    let failed = Number(message.failed) || 0;
    let had = 0, inactive = 0;
    const errors = new Map();
    do {
      if (remaining() < RESERVE_MS) {
        await enqueue([{ host, at: message.at, week, cursor, count, failed }]);
        await store.digestSendIs(list, week, "sending", now().toISOString(), count);
        return { done: "continued", subject: issue.subject, count };
      }
      const page = await store.confirmedSubscribers(list, { limit: PAGE, cursor });
      const results = await paced(page.emails, async (email) => {
        if (!EMAIL.test(email)) return "failed";
        if (!(await store.recordDigestDelivery(email, list, week, keepUntil))) return "had";
        try {
          await sendEmail(sesInput(digestEmail(issue, host, list, email, from, env.DIGEST_TOKEN_SECRET), env.SES_CONFIGURATION_SET));
          return "sent";
        } catch (error) {
          const name = `${error?.name || "Error"} (HTTP ${error?.$metadata?.httpStatusCode ?? "none"})`;
          errors.set(name, (errors.get(name) || 0) + 1);
          if (recipientRefused(error)) {
            await store.suppressSubscriber(list, email);
            return "inactive";
          }
          // Not sent: the next run tries it again.
          await store.removeDigestDelivery(email, list, week);
          return "failed";
        }
      });
      for (const result of results) {
        if (result === "sent") count++;
        else if (result === "had") had++;
        else if (result === "inactive") inactive++;
        else failed++;
      }
      cursor = page.cursor;
    } while (cursor);
    // By the error's name alone: SES's message may quote an address.
    for (const [name, n] of errors) log(`Digest ${host}: SES answered ${name} for ${n} emails`);
    if (failed) {
      await store.digestSendIs(list, week, "partial", now().toISOString(), count);
      throw new Error(`${failed} emails of "${issue.subject}" weren't sent (${count} were): the next run tries them again`);
    }
    await store.digestSendIs(list, week, "sent", now().toISOString(), count);
    return { done: "sent", subject: issue.subject, count, had, inactive };
  }

  // ---- Testing ---------------------------------------------------------------------

  async function test({ host, to } = {}) {
    host = String(host || "").toLowerCase();
    const addresses = [...new Set((Array.isArray(to) ? to : [to]).map((a) => String(a || "").trim().toLowerCase()))];
    if (!addresses.length || addresses.length > TEST_MAX || !addresses.every((a) => EMAIL.test(a))) {
      throw new Error(`a test is sent to 1 to ${TEST_MAX} email addresses`);
    }
    const read = await issueOf(host);
    if (!read.issue) throw new Error(`${host} has no issue to send: ${read.done}`);
    const { issue } = read;
    const from = senderOf(issue, host);
    const list = tagName(townOf(host), LANG);
    for (const email of addresses) {
      const message = digestEmail(issue, host, list, email, from, env.DIGEST_TOKEN_SECRET);
      // No one's own unsubscribe: the page alone, which unsubscribes no one.
      const page = `https://${host}/digest/unsubscribe/`;
      await sendEmail(sesInput({
        ...message, subject: `${TEST_PREFIX}${issue.subject}`, unsubscribe: null,
        html: issue.body.split(UNSUBSCRIBE_TAG).join(page), text: `${TEST_PREFIX}${issue.subject}\n\nRead it on the site: ${issue.link}`,
        tags: { kind: "digest-test", list },
      }, env.SES_CONFIGURATION_SET));
    }
    log(`Digest ${host}: test of "${issue.subject}" sent to ${addresses.length} addresses`);
    return { host, subject: `${TEST_PREFIX}${issue.subject}`, sent: addresses.length };
  }

  return { plan, sendTown, test };
}
