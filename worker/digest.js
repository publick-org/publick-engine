// The weekly digest's email (pipeline/digest.py), through Buttondown's API
// (https://docs.buttondown.com/api-introduction): the signup form's address,
// which the sites Worker (sites.js) answers, and the Sunday send, which the
// scheduler (scheduler.js) starts.
//
// Every town's readers are on one Buttondown newsletter, each tagged with the
// town and language they signed up for ("gloucester-ma-en"); a town's issue is
// sent to its tag alone. Tags are a paid Buttondown feature.
//
// Signing up: the form on a town's /digest/ page posts here, to its own
// address (the pages' Content-Security-Policy allows a form nowhere else).
// A new address is added unconfirmed, and Buttondown emails it to confirm; an
// address already confirmed gets the town's tag; one that unsubscribed, or
// never confirmed, is asked to confirm again; one Buttondown won't send to
// (bounced, marked as spam) is left alone. Every one is answered the same
// way, so the form never says whether an address is subscribed. Buttondown is
// given the reader's IP address, for its firewall, which flags an address
// submitting many signups: the form has no CAPTCHA. A signup the firewall blocks
// is sent once more past it (postSubscriber). With SIGNUP_LIMITER bound, the
// Worker also limits how often one IP address, and one email address, can sign
// up (withinLimits).
//
// Sending: on each DIGEST_CRON trigger the scheduler reads each digest town (its
// hostname, from the TOWNS_KEY list in DIGEST_STORE, or else DIGEST_TOWNS; none,
// and nothing is sent; digestTowns) for its newest issue
// (/digest/feed.xml), and sends it once its date has passed (Sunday at 7 AM,
// the town's time; the engine's digest.SEND_TIME), within SEND_WINDOW_HOURS: an
// issue isn't sent late, nor twice (each issue sent is recorded in DIGEST_STORE
// by its town and week, before it's sent). A town whose newest issue is still
// last week's at this week's last try fails the run, so a week skipped (neither
// its Saturday nor its Sunday build published) is seen; so does an issue that
// came, or couldn't be sent, until its window had closed, in the hour after.
// Each town takes one request, and a few more when it's sending: Buttondown's
// tags are listed only when a town's tag isn't in DIGEST_STORE yet, and its
// emails never.
//
// Splitting the run: with DIGEST_QUEUE bound (a Cloudflare Queue, DIGEST_QUEUE_NAME), the scheduled run only
// puts one message for each town on the queue, a hundred to a request (sendDigests), and the queue's consumer,
// the same Worker, sends each town's issue (sendQueued), a few towns to an invocation, each with its own limits
// on subrequests and time. So no single run handles every town, however many there are. A consumer that stops
// partway has its towns not yet done delivered again; one whose tries all stop goes to DIGEST_DEAD_LETTER_QUEUE,
// whose messages are recorded as not reached, as is one that comes 45 minutes or more after its run. A town's failure
// in the consumer is recorded in DIGEST_STORE (FAILED_PREFIX) and reported by the next scheduled run, an hour later,
// all together in one issue update; the towns not reached are counted in one line. Each run puts the towns on the
// queue in a new order, so a backlog leaves out different towns each hour, not the same ones.
// Without DIGEST_QUEUE, the scheduled run sends every town itself, one after another, as before.
//
// Testing: sendTest() sends an issue at once to the addresses given and no
// subscriber, run by hand (worker/digest-test.js).
//
// Environment: BUTTONDOWN_SUBSCRIBE_KEY (the sites Worker's: subscribers read
// and write, sending disabled) and BUTTONDOWN_SEND_KEY (the scheduler's:
// emails read and write, sending enabled), secrets; DIGEST_STORE, a KV namespace bound to
// the scheduler (keys below), which holds the list of towns; DIGEST_TOWNS, the list as a
// Worker variable, read only when DIGEST_STORE has none; optionally DIGEST_QUEUE, a Queue
// producer binding, with the scheduler as its consumer; and, optionally, SIGNUP_LIMITER, a
// rate limiting binding for the sites Worker.

export const API = "https://api.buttondown.com/v1";
export const SIGNUP_PATH = "/digest/subscribe";
// The most a signup form's body may be: an address, a language, the honeypot, and room to spare.
export const MAX_FORM_BYTES = 4096;
// Every hour of Sunday and Monday, UTC: all of Sunday in every US time zone. Days by name:
// Cloudflare numbers them 1 (Sunday) to 7, not cron's usual 0 to 6, and refuses a 0.
export const DIGEST_CRON = "35 * * * SUN,MON";
export const SEND_WINDOW_HOURS = 6;
// What the sites Worker answers, with a 404, for a town it has no site for yet (worker/sites.js).
const NO_SITE = "No site here.";
// The digest's languages: English for now.
export const LANGUAGES = ["en"];
// The start of a test's subject, so it's never mistaken for (or taken as) the issue sent.
export const TEST_PREFIX = "[Test] ";
// Buttondown's email template: "naked", none at all. Its others end each email with the issue's
// number, counted across every town, and a link to subscribe on Buttondown's own page, where a
// signup gets no town's tag and so is never sent an issue. The issue's own footer (the engine's
// digest_email.html) has the unsubscribe link and postal address in their place.
export const TEMPLATE = "naked";
// Buttondown's tag for each reader's own unsubscribe link: without it an email has none.
export const UNSUBSCRIBE_TAG = "{{ unsubscribe_url }}";
// The footer's postal address until it's filled in (MAILING_ADDRESS, the engine's pipeline/digest.py).
export const ADDRESS_PLACEHOLDER = "[mailing address]";
// A test's draft is deleted by the next test made this long after it, by when it's sent.
const TEST_KEEP_MINUTES = 10;
// Subscribers Buttondown won't send to, or who asked not to be added again: left as they are.
const LEAVE_ALONE = ["blocked", "complained", "undeliverable", "removed"];
// Subscribers asked to confirm (again) when they sign up: they unsubscribed, or never confirmed.
const CONFIRM_AGAIN = ["unsubscribed", "unactivated"];
// DIGEST_STORE's keys: "sent/<host>/<the issue's Monday>", an issue sent (or being sent), kept SENT_KEEP_DAYS;
// "tag/<tag name>", the ID of a town's tag in Buttondown, or "" for a town with no tag yet when last looked,
// which is looked for again after NO_TAG_RECHECK_HOURS; TOWNS_KEY, the digest's towns, comma- or
// space-separated hostnames, written when the scheduler is deployed (the network's worker.yml); and, with
// DIGEST_QUEUE, "failed/<when>/<host>", a town the consumer couldn't send (its error in the key's metadata),
// kept FAILED_KEEP_DAYS, "failed-hours/<hour>" for each hour that has one, and REPORTED_KEY, the time up to which
// they've been reported.
const SENT_KEEP_DAYS = 120;
const NO_TAG_RECHECK_HOURS = 24;
// Pages of Buttondown's tags read before the run fails rather than miss a town's tag: 100 a page.
const TAG_PAGES = 100;
export const TOWNS_KEY = "towns";
export const FAILED_PREFIX = "failed/";
// How a failure that is a town the consumer never got to begins.
const NOT_REACHED = "not reached";
export const REPORTED_KEY = "failed-reported";
const FAILED_KEEP_DAYS = 14;
// A failure recorded this recently is left for the next run's report: KV's list can lag a write by up to a minute.
const FAILED_SETTLE_MINUTES = 5;
// The most of a town's error kept with its failure: a key's metadata holds 1,024 bytes.
const FAILED_MESSAGE_CHARS = 700;
// The queues, as the network's wrangler.scheduler.toml names them; they must match, as written.
export const DIGEST_QUEUE_NAME = "publick-digest";
export const DIGEST_DEAD_LETTER_QUEUE = "publick-digest-unsent";
// The most messages one request puts on a queue (Cloudflare's limit for sendBatch).
const QUEUE_BATCH = 100;
// A town's message delivered this long after its run isn't sent from: the next run puts its own, and well before
// then, so the two aren't sent from at once.
const QUEUE_STALE_MINUTES = 45;
// The most towns named one by one among those not reached in a report; the rest are counted.
const NOT_REACHED_NAMED = 20;
// Where the hours with a failure are marked ("failed-hours/<YYYY-MM-DDTHH>"), so a report lists only those hours.
const FAILED_HOURS_PREFIX = "failed-hours/";
export const EMAIL = /^[^\s@<>()",;:]+@[^\s@<>()",;:]+\.[^\s@<>()",;:]+$/;

function buttondown(key, path, init = {}) {
  return fetch(path.startsWith("https://") ? path : `${API}${path}`, {
    ...init,
    headers: {
      Authorization: `Token ${key}`,
      "User-Agent": "publick",
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
}

async function ok(response, what) {
  if (!response.ok) throw new Error(`${what}: HTTP ${response.status} ${await response.text()}`);
  return response;
}

// Buttondown's code for an error ("email_invalid"), or "" for none.
async function errorCode(response) {
  try {
    return String((await response.json()).code || "").replace(/[^a-z_]/g, "");
  } catch {
    return "";
  }
}

// As ok(), for a reader's address: the error names Buttondown's code alone, never its text, which
// may quote the address, so the Worker's logs keep none.
async function okQuietly(response, what) {
  if (response.ok) return response;
  const code = await errorCode(response);
  throw new Error(`${what}: HTTP ${response.status}${code ? ` ${code}` : ""}`);
}

// The town a site's hostname is for: gloucester-ma.publick.org -> gloucester-ma.
export function townOf(host) {
  return host.toLowerCase().split(".")[0];
}

export function tagName(town, lang) {
  return `${town}-${lang}`;
}

// ---- Signing up -------------------------------------------------------------

// Buttondown's firewall blocks a signup it judges suspicious (subscriber_blocked), as it does every
// signup from an IP address that has made several lately: a household's, or one a mobile network
// shares among many phones. A blocked signup is sent once more with this header, which skips the
// firewall, and which Buttondown allows five times an hour (then 429). The Worker's own checks (the
// hidden field, withinLimits) have already passed, and the address must still confirm.
export const BYPASS_FIREWALL = "X-Buttondown-Bypass-Firewall";

// Posts a subscriber, and, if the firewall blocks it, once more past the firewall.
async function postSubscriber(key, fields, headers, what) {
  const post = (extra) => buttondown(key, "/subscribers", {
    method: "POST", headers: { ...headers, ...extra }, body: JSON.stringify(fields),
  });
  let response = await post({});
  if (response.status === 400 && (await errorCode(response.clone())) === "subscriber_blocked") {
    console.log(`Digest signup: ${what} was blocked by Buttondown's firewall, so it's sent again past it`);
    response = await post({ [BYPASS_FIREWALL]: "true" });
  }
  return okQuietly(response, what);
}

// Adds an address to the newsletter with a town's tag, as the top of this file says.
// Returns what was done: "added", "tagged", "confirm_again", or "left_alone".
export async function addSubscriber(key, email, tag, { ip = null, referrer = "" } = {}) {
  const fields = { email_address: email, tags: [tag], referrer_url: referrer, ...(ip ? { ip_address: ip } : {}) };
  const found = await buttondown(key, `/subscribers/${encodeURIComponent(email)}`);
  if (found.status === 404) {
    // Unconfirmed, the default: Buttondown asks the address to confirm.
    await postSubscriber(key, fields, {}, "adding a subscriber");
    return "added";
  }
  const subscriber = await (await okQuietly(found, "looking up a subscriber")).json();
  if (LEAVE_ALONE.includes(subscriber.type)) return "left_alone";
  const again = CONFIRM_AGAIN.includes(subscriber.type);
  // "add" merges the tag into the subscriber's others. Without a type it would also take back an
  // unsubscribe, unasked, so one who left (or never confirmed) is asked to confirm again.
  await postSubscriber(key, { ...fields, ...(again ? { type: "unactivated" } : {}) },
    { "X-Buttondown-Collision-Behavior": "add" }, "tagging a subscriber");
  return again ? "confirm_again" : "tagged";
}

// Whether a signup is within SIGNUP_LIMITER's limits (a Workers rate limiting binding, set in the
// network's wrangler.toml), counted for the visitor's IP address and, apart, for the address being
// signed up, so a script can't have Buttondown send someone confirmation after confirmation. The
// address is counted by its hash, so it isn't kept anywhere. Without the binding every signup is
// within limits (a site served without the network's wrangler.toml); with it, a limiter that fails
// lets none through, as a signup it can't count could be one too many.
export async function withinLimits(env, request, email) {
  if (!env.SIGNUP_LIMITER) return true;
  try {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(email.toLowerCase()));
    const hash = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
    const keys = [`email:${hash}`, `ip:${request.headers.get("CF-Connecting-IP") || "unknown"}`];
    const results = await Promise.all(keys.map((key) => env.SIGNUP_LIMITER.limit({ key })));
    if (results.every((r) => r.success)) return true;
    console.error("Digest signup: over the rate limit");
    return false;
  } catch (error) {
    console.error(`Digest signup: the rate limit couldn't be checked, so the signup wasn't passed on: ${error.message}`);
    return false;
  }
}

// The pages the form leads to in a language other than English, which the build makes when the form is on that
// language's pages: es/digest/thanks/ for Spanish. (The digest itself, and its tag, are in LANGUAGES alone.)
export function answerPrefix(lang, manifest) {
  const code = String(lang || "");
  return /^[a-z]{2}$/.test(code) && code !== "en" && manifest?.files?.[`${code}/digest/thanks/index.html`] ? `/${code}` : "";
}

// A URL-encoded body of at most MAX_FORM_BYTES, read no further than that: its fields, or null if it's longer.
export async function smallForm(request) {
  if (!request.body) return new URLSearchParams();
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_FORM_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new URLSearchParams(new TextDecoder().decode(bytes));
}

// The answer to the signup form: on to the town's "check your email" page, or its "that didn't work" page, in
// the language of the page the form was on, where the site has them in it (answerPrefix).
export async function subscribe(request, env, url, manifest = null) {
  let prefix = "";
  const answer = (page) => new Response(null, {
    status: 303,
    headers: { Location: `${url.origin}${prefix}/digest/${page}/`, "Cache-Control": "no-store" },
  });
  // Only the town's own pages post here.
  if (request.headers.get("Origin") !== url.origin) return new Response("Forbidden", { status: 403 });
  // Only what the form sends: a few fields, URL-encoded. Anything else (a file upload, a body of megabytes)
  // isn't parsed: a body that says it's too long isn't read, and one that turns out longer (sent in chunks,
  // with no Content-Length) stops being read at MAX_FORM_BYTES.
  const length = Number(request.headers.get("Content-Length") || 0);
  const type = request.headers.get("Content-Type") || "";
  if (length > MAX_FORM_BYTES || !/^application\/x-www-form-urlencoded\b/i.test(type)) return answer("problem");
  let form;
  try {
    form = await smallForm(request);
  } catch {
    return answer("problem");
  }
  if (!form) return answer("problem");
  prefix = answerPrefix(form.get("lang"), manifest);
  // A field people don't see, which bots fill in: answered as if done, and nothing sent.
  if (form.get("website")) return answer("thanks");
  const email = String(form.get("email") || "").trim();
  if (email.length > 254 || !EMAIL.test(email)) return answer("problem");
  const lang = LANGUAGES.includes(form.get("lang")) ? form.get("lang") : LANGUAGES[0];
  if (!(await withinLimits(env, request, email))) return answer("problem");
  if (!env.BUTTONDOWN_SUBSCRIBE_KEY) {
    console.error("Digest signup: BUTTONDOWN_SUBSCRIBE_KEY isn't set.");
    return answer("problem");
  }
  try {
    await addSubscriber(env.BUTTONDOWN_SUBSCRIBE_KEY, email, tagName(townOf(url.hostname), lang), {
      ip: request.headers.get("CF-Connecting-IP"),
      referrer: request.headers.get("Referer") || `${url.origin}/digest/`,
    });
  } catch (error) {
    console.error(`Digest signup on ${url.hostname}: ${error.message}`);
    return answer("problem");
  }
  return answer("thanks");
}

// ---- Sending ----------------------------------------------------------------

function unescapeXml(text) {
  return text.replace(/&(lt|gt|quot|apos|amp|#\d+|#x[0-9a-f]+);/gi, (_, e) => {
    const named = { lt: "<", gt: ">", quot: '"', apos: "'", amp: "&" }[e.toLowerCase()];
    if (named) return named;
    return String.fromCodePoint(e[1].toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
  });
}

// The newest issue in a town's /digest/feed.xml (pipeline/build_site.py write_digest_feed): its
// subject (the site's name and the issue's title), link, due date, and body; null for a feed with none.
export function newestIssue(feed) {
  const channel = feed.match(/<channel>\s*<title>([^<]*)<\/title>/);
  const item = feed.match(/<item><title>([^<]*)<\/title><link>([^<]*)<\/link>[\s\S]*?<pubDate>([^<]*)<\/pubDate><description>([^<]*)<\/description><\/item>/);
  if (!channel || !item) return null;
  // The channel is "<site name>: <the feed's name>".
  const site = unescapeXml(channel[1]).replace(/: [^:]*$/, "");
  return {
    site,
    subject: `${site}: ${unescapeXml(item[1])}`,
    link: unescapeXml(item[2]),
    due: new Date(item[3]),
    body: unescapeXml(item[4]),
  };
}

// Every page of a list from Buttondown's API, up to maxPages; more fails, rather than leave some out.
async function listAll(key, path, what, maxPages = 20) {
  const results = [];
  let next = path;
  for (let pages = 0; next && pages < maxPages; pages++) {
    const page = await (await ok(await buttondown(key, next), what)).json();
    results.push(...page.results);
    next = page.next;
  }
  if (next) throw new Error(`${what}: more than ${maxPages} pages`);
  return results;
}

// An issue's week: its Monday, from its link, or its due date for a link without one.
export function issueWeek(issue) {
  const monday = issue.link.match(/\/digest\/(\d{4}-\d{2}-\d{2})\/?$/);
  return monday ? monday[1] : issue.due.toISOString().slice(0, 10);
}

// Where an issue's sending is recorded in DIGEST_STORE: its town and its week.
export function sentKey(host, issue) {
  return `sent/${host}/${issueWeek(issue)}`;
}

// A tag's ID in Buttondown, from DIGEST_STORE, or else from Buttondown's tags, listed once a run and stored;
// null for a town no one has signed up for (Buttondown makes its tag with the first signup).
async function tagId(env, name, cache) {
  const stored = await env.DIGEST_STORE.get(`tag/${name}`);
  if (stored !== null) return stored || null;
  cache.tags ??= await listAll(env.BUTTONDOWN_SEND_KEY, "/tags?page_size=100", "listing tags", TAG_PAGES);
  const tag = cache.tags.find((t) => t.name === name);
  await env.DIGEST_STORE.put(`tag/${name}`, tag ? tag.id : "",
    tag ? {} : { expirationTtl: NO_TAG_RECHECK_HOURS * 3600 });
  return tag ? tag.id : null;
}

// An issue as Buttondown takes an email's body: the HTML as it is, in its "fancy" editor's mode. One
// without an unsubscribe link isn't sent, nor tested.
function emailBody(issue) {
  if (!issue.body.includes(UNSUBSCRIBE_TAG)) throw new Error(`the issue has no unsubscribe link (${UNSUBSCRIBE_TAG})`);
  return `<!-- buttondown-editor-mode: fancy -->\n${issue.body}`;
}

// Sends one town's newest issue if it's due and not sent yet. Returns what was done.
export async function sendTown(env, host, now, cache) {
  const response = await env.SITES.fetch(`https://${host}/digest/feed.xml`);
  if (!response.ok) {
    // A town whose site isn't published yet (its first fetches haven't run: the sites Worker has no manifest
    // for it, worker/sites.js) has nothing to send. Any other failure, a published site's included, fails the run.
    if (response.status === 404 && (await response.text()).trim() === NO_SITE) return { host, done: "no_site" };
    throw new Error(`its feed: HTTP ${response.status}`);
  }
  const issue = newestIssue(await response.text());
  if (!issue || Number.isNaN(issue.due.getTime())) return { host, done: "no_issue" };
  const late = now - issue.due;
  // The newest issue is last week's at this week's last try: this week's never came, and the week is
  // skipped. Said once, so it isn't skipped unseen. (Within an hour: the week clocks change, a week
  // isn't 168 hours, and this says so an hour early or late.)
  const sinceNext = late - 7 * 24 * 3600_000;
  if (sinceNext >= (SEND_WINDOW_HOURS - 1) * 3600_000 && sinceNext < SEND_WINDOW_HOURS * 3600_000) {
    throw new Error(`this week's issue isn't in its feed by its last try (the newest is "${issue.subject}"), so this ` +
      "week isn't sent: the town's Saturday and Sunday builds may not have published, or the week had no meetings and no new minutes");
  }
  // Due, or closed within the hour: an issue not sent in its window is said once, in the hour after it.
  const window = SEND_WINDOW_HOURS * 3600_000;
  if (late < 0 || late >= window + 3600_000) return { host, done: "not_due", subject: issue.subject };
  const sentAs = sentKey(host, issue);
  if ((await env.DIGEST_STORE.get(sentAs)) !== null) return { host, done: "already_sent", subject: issue.subject };
  const tag = await tagId(env, tagName(townOf(host), "en"), cache);
  // No tag: no one has signed up for this town yet.
  if (!tag) return { host, done: "no_subscribers", subject: issue.subject };
  if (late > window) {
    throw new Error(`this week's issue ("${issue.subject}") wasn't sent within ${SEND_WINDOW_HOURS} hours of its time, ` +
      "so it isn't sent: it came late (the town's Saturday and Sunday builds were late or failed), or each try failed");
  }
  if (issue.body.includes(ADDRESS_PLACEHOLDER)) {
    throw new Error("the issue's footer has no mailing address yet (MAILING_ADDRESS in the engine's pipeline/digest.py)");
  }
  const monday = issue.link.match(/\/digest\/(\d{4}-\d{2}-\d{2})\/?$/);
  const email = {
    subject: issue.subject,
    body: emailBody(issue),
    template: TEMPLATE,
    status: "about_to_send",
    // Only the town's own readers: an email without this would go to every town's.
    filters: { predicate: "and", groups: [], filters: [{ field: "subscriber.tags", operator: "contains", value: tag }] },
    // The town's site is the archive, and its pages take corrections; comments go through the site's contact.
    archival_mode: "disabled",
    commenting_mode: "disabled",
    canonical_url: issue.link,
    ...(monday ? { slug: `${townOf(host)}-${monday[1]}` } : {}),
  };
  if (!email.filters.filters.length || !email.filters.filters[0].value) throw new Error("an email without its town's tag");
  // Recorded first, so a run stopped after Buttondown has the email doesn't send it again. A send Buttondown
  // refuses is taken back, to be tried next hour; one whose answer never came isn't, as it may have gone.
  await env.DIGEST_STORE.put(sentAs, JSON.stringify({ subject: issue.subject, at: now.toISOString() }),
    { expirationTtl: SENT_KEEP_DAYS * 24 * 3600 });
  let answer;
  try {
    // Buttondown asks each key once to confirm it means to send (API version 2026-04-01).
    answer = await buttondown(env.BUTTONDOWN_SEND_KEY, "/emails", {
      method: "POST", headers: { "X-Buttondown-Live-Dangerously": "true" }, body: JSON.stringify(email),
    });
  } catch (error) {
    throw new Error(`sending: ${error.message}. It may have been sent, so it isn't tried again: see Buttondown's ` +
      `emails, and to send it, delete ${sentAs} from DIGEST_STORE within its window`);
  }
  if (!answer.ok) await env.DIGEST_STORE.delete(sentAs);
  await ok(answer, "sending");
  return { host, done: "sent", subject: issue.subject };
}

// The digest's towns: the TOWNS_KEY list in DIGEST_STORE, or, until one is written there, DIGEST_TOWNS. (To go back
// to DIGEST_TOWNS alone, delete TOWNS_KEY.)
export async function digestTowns(env) {
  const stored = env.DIGEST_STORE ? await env.DIGEST_STORE.get(TOWNS_KEY) : null;
  const list = stored !== null ? stored : env.DIGEST_TOWNS || "";
  return [...new Set(list.split(/[\s,]+/).filter(Boolean).map((host) => host.toLowerCase()))];
}

function sendTownLogged(env, host, now, cache) {
  return sendTown(env, host, now, cache).then((result) => {
    console.log(`Digest ${host}: ${result.done}${result.subject ? ` (${result.subject})` : ""}`);
    return result;
  });
}

// Records a town the consumer couldn't send, for the next scheduled run to report (reportedFailures).
export async function recordFailure(env, host, runAt, message, now = new Date(), hoursMarked = new Set()) {
  console.error(`Digest ${host}: ${message}`);
  const expirationTtl = FAILED_KEEP_DAYS * 24 * 3600;
  await env.DIGEST_STORE.put(`${FAILED_PREFIX}${now.toISOString()}/${host}`, "", {
    expirationTtl, metadata: { run: runAt.toISOString(), message: message.slice(0, FAILED_MESSAGE_CHARS) },
  });
  const hour = now.toISOString().slice(0, 13);
  // Marked once: invocations at once write the same key, which KV takes about once a second (a 429 past that), so
  // one already there isn't written again, and a write refused is left to the invocation that wrote it.
  if (!hoursMarked.has(hour)) {
    hoursMarked.add(hour);
    const marker = `${FAILED_HOURS_PREFIX}${hour}`;
    try {
      if ((await env.DIGEST_STORE.get(marker)) === null) await env.DIGEST_STORE.put(marker, "", { expirationTtl });
    } catch (error) {
      console.error(`Digest: marking the hour ${hour}'s failures: ${error.message}`);
    }
  }
}

// The failures recorded since the last report (REPORTED_KEY) and up to a few minutes ago: { errors, until }, the
// errors naming each town and its run, but for the towns not reached, which are counted in one error, naming a few.
// Lists the hours with a failure (FAILED_HOURS_PREFIX, kept as long as the failures), then the failures of each of
// those since the last report's hour, so a run reads only the hours that had failures, however many the days before
// had. markReported() moves REPORTED_KEY to `until` once they're reported.
export async function reportedFailures(env, now) {
  const until = new Date(now - FAILED_SETTLE_MINUTES * 60_000).toISOString();
  const since = (await env.DIGEST_STORE.get(REPORTED_KEY)) || "";
  const hours = [];
  let cursor;
  do {
    const page = await env.DIGEST_STORE.list({ prefix: FAILED_HOURS_PREFIX, cursor });
    hours.push(...page.keys.map((k) => k.name.slice(FAILED_HOURS_PREFIX.length)));
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  const errors = [];
  const notReached = [];
  for (const hour of hours.filter((h) => h >= since.slice(0, 13) && h <= until.slice(0, 13))) {
    let cursor;
    do {
      const page = await env.DIGEST_STORE.list({ prefix: `${FAILED_PREFIX}${hour}`, cursor });
      for (const { name, metadata } of page.keys) {
        const [when, host] = name.slice(FAILED_PREFIX.length).split("/");
        if (when <= since || when > until) continue;
        const message = String(metadata?.message || "failed");
        if (message.startsWith(NOT_REACHED)) {
          notReached.push(host);
          continue;
        }
        const run = String(metadata?.run || "").slice(0, 16).replace("T", " ");
        errors.push(new Error(`${host}${run ? ` (the run at ${run} UTC)` : ""}: ${message}`));
      }
      cursor = page.list_complete ? undefined : page.cursor;
    } while (cursor);
  }
  if (notReached.length) {
    const towns = [...new Set(notReached)];
    const named = towns.slice(0, NOT_REACHED_NAMED).join(", ");
    errors.push(new Error(`${towns.length} towns weren't reached by the queue's consumer (its tries stopped, or it ` +
      `came to them 45 minutes or more after their run): ${named}${towns.length > NOT_REACHED_NAMED ? ", and more" : ""}. ` +
      "See the publick-digest queue's backlog and its consumer's errors on Cloudflare."));
  }
  return { errors, until };
}

// Marks the failures up to `until` (from reportedFailures) reported.
export async function markReported(env, until) {
  if (until) await env.DIGEST_STORE.put(REPORTED_KEY, until);
}

// The digest's run: each digest town (digestTowns). With DIGEST_QUEUE, each is put on the queue for the consumer
// (sendQueued) to send, and the run reports the towns the consumer couldn't send since the last report; without it,
// each is sent here, one after another. One town failing doesn't stop the others; any failing fails the run,
// naming each.
export async function sendDigests(env, now = new Date()) {
  const towns = await digestTowns(env);
  if (!towns.length) return [];
  if (!env.BUTTONDOWN_SEND_KEY) throw new Error("The digest has towns, but BUTTONDOWN_SEND_KEY isn't set");
  if (!env.DIGEST_STORE) throw new Error("The digest has towns, but the DIGEST_STORE KV namespace isn't bound");
  const results = [];
  const failed = [];
  let reportedUntil = null;
  if (env.DIGEST_QUEUE) {
    try {
      const reported = await reportedFailures(env, now);
      failed.push(...reported.errors);
      reportedUntil = reported.until;
    } catch (error) {
      failed.push(new Error(`reading the towns the queue couldn't send: ${error.message}`));
    }
    const at = now.toISOString();
    // In a new order each run, so a backlog the consumer can't clear within the hour doesn't leave the same towns out.
    shuffle(towns);
    for (let i = 0; i < towns.length; i += QUEUE_BATCH) {
      const slice = towns.slice(i, i + QUEUE_BATCH);
      try {
        await env.DIGEST_QUEUE.sendBatch(slice.map((host) => ({ body: { host, at } })));
        results.push(...slice.map((host) => ({ host, done: "queued" })));
      } catch (error) {
        failed.push(new Error(`${slice.join(", ")}: not put on the queue: ${error.message}`));
      }
    }
    console.log(`Digest: ${results.length} of ${towns.length} towns put on the queue`);
  } else {
    const cache = {};
    for (const host of towns) {
      try {
        results.push(await sendTownLogged(env, host, now, cache));
      } catch (error) {
        failed.push(new Error(`${host}: ${error.message}`));
      }
    }
  }
  if (failed.length) {
    // The caller marks the failures reported once its report is made (markReported).
    throw Object.assign(new AggregateError(failed, failed.map((e) => e.message).join("; ")), { reportedUntil });
  }
  await markReported(env, reportedUntil);
  return results;
}

function shuffle(items) {
  for (let i = items.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [items[i], items[j]] = [items[j], items[i]];
  }
  return items;
}

// The queue's consumer: each message a town to send for the scheduled run at its time. Each town is acknowledged
// once it's done or its failure is recorded, so a consumer stopped partway (past a limit) has only the towns not
// yet done delivered again. A message from DIGEST_DEAD_LETTER_QUEUE, whose tries all stopped, and one delivered
// 45 minutes or more after its run (the next run puts the town on the queue again), are recorded as not reached.
// Queues delivers at least once: a message repeated within a batch is done once, and the sent/ record before each
// send keeps a repeat in another batch from sending again, but for two run at the same moment in different places
// (KV's writes take up to a minute to be seen everywhere), which Queues makes rare.
export async function sendQueued(batch, env, now = new Date()) {
  const dead = batch.queue === DIGEST_DEAD_LETTER_QUEUE;
  const cache = {};
  const seen = new Set();
  const hoursMarked = new Set();
  for (const message of batch.messages) {
    const host = typeof message.body?.host === "string" ? message.body.host : "";
    const runAt = new Date(message.body?.at);
    if (!host || Number.isNaN(runAt.getTime())) {
      console.error(`Digest: a queued message without a town and its run's time: ${JSON.stringify(message.body)}`);
      message.ack();
      continue;
    }
    // A message delivered twice in one batch (Queues delivers at least once) is done once.
    if (seen.has(`${host} ${message.body.at}`)) {
      message.ack();
      continue;
    }
    seen.add(`${host} ${message.body.at}`);
    if (message.attempts > 1) console.log(`Digest ${host}: try ${message.attempts}`);
    try {
      if (dead) throw new Error(`${NOT_REACHED}: its tries in the queue all stopped before it was done`);
      if (now - runAt >= QUEUE_STALE_MINUTES * 60_000) {
        throw new Error(`${NOT_REACHED}: its message came ${Math.round((now - runAt) / 60_000)} minutes after its run, ` +
          "so it's left to the next run");
      }
      await sendTownLogged(env, host, runAt, cache);
    } catch (error) {
      await recordFailure(env, host, runAt, error.message, now, hoursMarked);
    }
    message.ack();
  }
}

// ---- Testing ----------------------------------------------------------------

// Deletes the earlier tests' drafts, but for any made in the last few minutes (by a test still sending).
// Returns how many were deleted.
export async function deleteTests(key, now = new Date()) {
  const since = now - TEST_KEEP_MINUTES * 60_000;
  const drafts = await listAll(key, "/emails?status=draft&excluded_fields=body", "listing drafts");
  const old = drafts.filter((e) => (e.subject || "").startsWith(TEST_PREFIX) && new Date(e.creation_date) < since);
  for (const draft of old) {
    await ok(await buttondown(key, `/emails/${encodeURIComponent(draft.id)}`, { method: "DELETE" }), "deleting an earlier test");
  }
  return old.length;
}

// Sends an issue now, as it would go on Sunday, to the addresses given and no subscriber: a draft,
// with "[Test] " before its subject, sent to those addresses alone. Returns the subject.
export async function sendTest(key, issue, recipients) {
  if (!recipients.length) throw new Error("no addresses to send the test to");
  const subject = `${TEST_PREFIX}${issue.subject}`;
  const draft = await (await ok(await buttondown(key, "/emails", {
    method: "POST",
    body: JSON.stringify({ subject, body: emailBody(issue), template: TEMPLATE, status: "draft", archival_mode: "disabled",
                           commenting_mode: "disabled", canonical_url: issue.link }),
  }), "making the test's draft")).json();
  // Quietly: Buttondown's answer may quote an address.
  await okQuietly(await buttondown(key, `/emails/${encodeURIComponent(draft.id)}/send-draft`, {
    method: "POST", headers: { "X-Buttondown-Live-Dangerously": "true" }, body: JSON.stringify({ recipients }),
  }), "sending the test");
  return subject;
}
