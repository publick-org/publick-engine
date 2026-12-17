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
// puts the rest on the queue ({host, at, week}, the list's record keeping where it got to) and stops: a list of any length is sent in
// as many invocations as it takes. Emails SES refuses are tried again by the next run, but not one it never
// answered, which may have gone; an address SES refuses for good (its suppression list) is marked suppressed.
// A message that waits STALE_MINUTES on the queue is a failure: the queue is behind.
//
// Each email is the issue's HTML with the subscription's own unsubscribe page in place of UNSUBSCRIBE_TAG, a
// one-click unsubscribe (RFC 8058) to DIGEST_UNSUBSCRIBE_PATH, both by its digestToken(), and a short text part.
// Its SES tags are kind "digest" and its list, so a bounce or complaint suppresses it (forms-events.mjs). It's from
// the site's name at the town's own address on DIGEST_FROM (sender() in worker/alerts.js), the name saying the state
// when another site in the bucket is for a town of the same name (makeNamesakes(), from listHosts()).
//
// Switch: nothing is sent or recorded unless DIGEST_SEND is "on". Otherwise each due town logs what it would send
// to how many, so the sender can run beside Buttondown's until its subscribers are moved.
//
// Testing: test({host, to}) sends a town's newest issue at once to the addresses given (at most TEST_MAX) and to
// no subscriber, its subject starting TEST_PREFIX, whatever DIGEST_SEND says.
//
// makeDigestSender({ env, store, getObject, listHosts, sendEmail, enqueue, now, log, info, sleep }) takes the
// environment (SITES_DOMAIN, DIGEST_FROM, DIGEST_TOKEN_SECRET, DIGEST_SEND, optionally DIGEST_SEND_RATE and
// SES_CONFIGURATION_SET), the store (forms-store.mjs), the sites bucket's reader (s3.mjs), listHosts() (the
// hostnames with a folder under sites/), SES's SendEmail, enqueue(bodies) (puts up to QUEUE_BATCH messages on the
// digest's queue, and throws if any isn't), the clock, the logs and a wait. `log` takes the failures and SES's
// errors (console.error: ERROR in the function's logs); `info` takes what became of each town and run, a send or
// not_due alike (console.log: INFO), so a search of the logs for errors finds only the failures.
import { makeNamesakes, sender } from "../alerts.js";
import { blobPrefix } from "../blobs.js";
import { EMAIL, SEND_WINDOW_HOURS, TEST_PREFIX, UNSUBSCRIBE_TAG, issueWeek, newestIssue, tagName, townOf } from "../digest.js";
import { FORMAT } from "../sites.js";
import { DIGEST_UNSUBSCRIBE_PATH, LABEL, digestToken, escapeHtml, pool, quiet, recipientRefused, sesInput, sha256 } from "./forms.mjs";
import { epoch } from "./forms-store.mjs";

// EventBridge's form of DIGEST_CRON (worker/digest.js): 35 minutes past every hour of Sunday and Monday, UTC.
export const DIGEST_SCHEDULE = "cron(35 * ? * SUN,MON *)";
// The most messages one request puts on the queue (SQS's limit for SendMessageBatch), and requests at once.
export const QUEUE_BATCH = 10;
const QUEUEING = 8;
// A town's message this long after its run isn't sent from: the next run puts its own.
const STALE_MINUTES = 45;
// A send that hasn't gone on for this long is taken to have stopped, and the next run (an hour after the last)
// takes it up. A send going on marks the time with each invocation, a few minutes apart.
const SENDING_STALE_MINUTES = 55;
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
  now = () => new Date(), log = console.error, info = console.log,
  sleep = (ms) => new Promise((done) => setTimeout(done, ms)),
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
    info(`Digest: ${hosts.length - notQueued.length} of ${hosts.length} sites put on the queue`);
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

  // Whether a site's town shares its name with another in the bucket, whose emails' names then say the state.
  const namesake = makeNamesakes(listHosts, { now: () => now().getTime(), log });

  async function senderOf(issue, host) {
    if (!env.DIGEST_FROM || !env.DIGEST_TOKEN_SECRET) throw new Error("DIGEST_FROM or DIGEST_TOKEN_SECRET isn't set");
    return sender({ ALERTS_FROM: env.DIGEST_FROM }, issue.site, townOf(host), await namesake(host));
  }

  // Runs work(item) for each item, at most `rate` a second, while the function has time: what became of each, in
  // their order, and the items not reached.
  async function paced(items, work, remaining) {
    const results = [];
    for (let i = 0; i < items.length; i += rate) {
      if (remaining() < RESERVE_MS) return { results, rest: items.slice(i) };
      const started = Date.now();
      results.push(...(await Promise.all(items.slice(i, i + rate).map(work))));
      const wait = 1000 - (Date.now() - started);
      if (wait > 0) await sleep(wait);
    }
    return { results, rest: [] };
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
      const counts = ["count", "had", "inactive", "invalid"].filter((k) => result[k]).map((k) => `${k} ${result[k]}`);
      info(`Digest ${host}: ${result.done}${result.subject ? ` (${result.subject})` : ""}${counts.length ? `: ${counts.join(", ")}` : ""}`);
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
    if (!continuing && started - runAt >= STALE_MINUTES * 60_000) {
      // Said as a failure: a queue this far behind may leave a town's issue unsent, and the next run's message
      // may wait as long.
      throw new Error(`its message waited ${Math.round((started - runAt) / 60_000)} minutes on the queue, so it isn't `
        + "sent from: the queue is behind, and the next run puts the town on it again");
    }
    const read = await issueOf(host);
    if (!read.issue) return read;
    const { issue } = read;
    const list = tagName(townOf(host), LANG);
    const week = issueWeek(issue);
    const late = started - issue.due;
    const window = SEND_WINDOW_HOURS * HOUR_MS;
    if (continuing) {
      // Another week's issue has come since this send started, or it's done: there's nothing left for this message.
      if (message.week !== week) return { done: "superseded" };
      if (!on) return { done: "off" };
      const record = await store.digestSend(list);
      if (record?.week !== week || record.state === "sent") return { done: "superseded" };
      if (!(await store.digestSendIs(list, week, "sending", started.toISOString(), progress(record)))) return { done: "superseded" };
      return sendList(host, issue, list, week, message.at, progress(record), remaining);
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
      // A list no one is on has nothing to send late (worker/digest.js: no tag, no subscribers).
      if (!(await store.confirmedSubscribers(list, { limit: PAGE })).emails.length && !record?.cursor) {
        return { done: "no_subscribers", subject: issue.subject };
      }
      throw new Error(`this week's issue ("${issue.subject}") wasn't sent within ${SEND_WINDOW_HOURS} hours of its time, `
        + "so the rest isn't sent: it came late (the town's Saturday and Sunday builds were late or failed), or each try failed");
    }
    const stale = new Date(started - SENDING_STALE_MINUTES * 60_000).toISOString();
    if (!(await store.startDigestSend(list, week, started.toISOString(), stale))) return { done: "in_progress", subject: issue.subject };
    return sendList(host, issue, list, week, message.at, { count: 0, failed: 0, cursor: null }, remaining);
  }

  // A send's counts so far and where it got to, as its record keeps them.
  function progress(record) {
    return { count: Number(record?.count) || 0, failed: Number(record?.failed) || 0, cursor: record?.cursor || null };
  }

  // Sends a list the issue from the address after `cursor` on, as far as the function's time allows; what's left
  // goes on the queue as {host, at, week}, the record keeping where it got to.
  async function sendList(host, issue, list, week, at, from0, remaining) {
    const from = await senderOf(issue, host);
    const keepUntil = epoch(now()) + DELIVERIES_KEEP_DAYS * DAY;
    let { count, failed, cursor } = from0;
    let had = 0, inactive = 0, invalid = 0, unknown = 0, stuck = 0;
    const errors = new Map();
    async function one({ email, unsubscribe }) {
      // An address no email can go to: left, as it can never be sent.
      if (!EMAIL.test(email)) return "invalid";
      if (!(await store.recordDigestDelivery(email, list, week, keepUntil))) return "had";
      try {
        // Its link must unsubscribe it: a subscription without the token's hash (moved from another provider, or
        // from before a new secret) gets it first.
        const hash = sha256(digestToken(env.DIGEST_TOKEN_SECRET, list, email));
        if (unsubscribe !== hash && !(await store.setUnsubscribe(list, email, hash))) {
          await store.removeDigestDelivery(email, list, week);
          return "had";
        }
      } catch (error) {
        log(`FAILED Digest ${host}: keeping an unsubscribe token: ${error?.name || "Error"}`);
        return "stuck";
      }
      try {
        await sendEmail(sesInput(digestEmail(issue, host, list, email, from, env.DIGEST_TOKEN_SECRET), env.SES_CONFIGURATION_SET));
        return "sent";
      } catch (error) {
        const status = error?.$metadata?.httpStatusCode;
        const name = `${error?.name || "Error"} (HTTP ${status ?? "none"})`;
        errors.set(name, (errors.get(name) || 0) + 1);
        try {
          if (recipientRefused(error)) {
            await store.suppressSubscriber(list, email);
            return "inactive";
          }
          // No answer: it may have gone, so it isn't tried again (worker/digest.js).
          if (status === undefined) return "unknown";
          // Refused: the next run tries it again.
          await store.removeDigestDelivery(email, list, week);
          return "failed";
        } catch {
          return "stuck";
        }
      }
    }
    for (;;) {
      if (remaining() < RESERVE_MS) return goOn();
      const page = await store.confirmedSubscribers(list, { limit: PAGE, cursor });
      const { results, rest } = await paced(page.subscribers, one, remaining);
      for (const result of results) {
        if (result === "sent") count++;
        else if (result === "had") had++;
        else if (result === "inactive") inactive++;
        else if (result === "invalid") invalid++;
        else if (result === "unknown") unknown++;
        else if (result === "stuck") stuck++;
        else failed++;
      }
      if (rest.length) {
        // Stopped partway through the page: on from the last address done.
        const done = page.subscribers.slice(0, page.subscribers.length - rest.length);
        cursor = done.length ? done.at(-1).email : cursor;
        return goOn();
      }
      cursor = page.cursor;
      if (!cursor) break;
    }
    // By the error's name alone: SES's message may quote an address.
    for (const [name, n] of errors) log(`Digest ${host}: SES answered ${name} for ${n} emails`);
    const problems = [];
    if (unknown) problems.push(`${unknown} had no answer from SES and may have gone, so they aren't tried again`);
    if (stuck) problems.push(`${stuck} weren't sent and couldn't be put back to try again (the table failed)`);
    if (failed) {
      await store.digestSendIs(list, week, "partial", now().toISOString(), { count, failed: 0 });
      problems.push(`${failed} weren't sent: the next run tries them again`);
    } else {
      await store.digestSendIs(list, week, "sent", now().toISOString(), { count, failed: 0 });
    }
    if (problems.length) throw new Error(`"${issue.subject}" was sent to ${count}; of the rest, ${problems.join("; ")}`);
    return { done: "sent", subject: issue.subject, count, had, inactive, invalid };

    async function goOn() {
      await store.digestSendIs(list, week, "sending", now().toISOString(), { count, failed, cursor });
      await enqueue([{ host, at, week }]);
      return { done: "continued", subject: issue.subject, count };
    }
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
    const from = await senderOf(issue, host);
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
    info(`Digest ${host}: test of "${issue.subject}" sent to ${addresses.length} addresses`);
    return { host, subject: `${TEST_PREFIX}${issue.subject}`, sent: addresses.length };
  }

  return { plan, sendTown, test };
}
