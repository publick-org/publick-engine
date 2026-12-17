// The forms' Lambda function: the POSTs a town's site takes on its own hostname, which CloudFront sends here, to
// the function's URL, by a cache behavior for each path. They are the weekly digest's signup (SIGNUP_PATH) with
// its confirmation and unsubscribe (DIGEST_CONFIRM_PATH, DIGEST_UNSUBSCRIBE_PATH), and the address alerts' (PATHS
// in worker/alerts.js). It answers them as the sites Worker does (worker/digest.js subscribe(), worker/alerts.js),
// keeping the follows and subscribers in DynamoDB (forms-store.mjs) and sending with Amazon SES.
//
// Who may ask: only CloudFront, which adds the header ORIGIN_SECRET_HEADER with the secret ORIGIN_SECRET to each
// request it sends here; the function's URL takes any request, and answers any other with a 403. The site is the
// one named by HOST_HEADER, which the form behaviors' viewer function (forms-viewer.js) copies from the visitor's
// Host: a single name under SITES_DOMAIN ("salem-ma.publick.org"), whose manifest
// (sites/<host>/current.json, pipeline/deploy.py) says which forms it has. Each instance keeps the few entries of a
// manifest the forms read, for at most MANIFEST_TTL_MS, so a publish is seen within a minute.
//
// The digest's signup: the form on a town's /digest/ page posts an address. A new one, or one that unsubscribed
// or never confirmed, is kept unconfirmed on the town's list ("<town>-<lang>", tagName() in worker/digest.js) and
// emailed a link to confirm: a page (/digest/confirm/?t=<token>) whose button posts the token to
// DIGEST_CONFIRM_PATH, so a mail scanner opening the link confirms nothing. An address already confirmed, or one
// that bounced or complained (suppressed), is sent nothing. Every one is answered the same way, so the form never
// says whether an address is subscribed. An unconfirmed address is deleted after UNCONFIRMED_DAYS.
//
// Each digest email (digest-sender.mjs) links the subscription's own unsubscribe page and has a one-click
// unsubscribe (RFC 8058), both by a token made from the list and the address with DIGEST_TOKEN_SECRET
// (digestToken(), an HMAC, so it's the same in every email): the page posts it to DIGEST_UNSUBSCRIBE_PATH, as a mail
// app does, ?m=<token>&l=<list>. The subscription is deleted, with its tokens; the answer is the same whether it
// was there or not.
//
// Limits: an address gets at most CONFIRMS_PER_DAY confirmation emails a day (UTC), the digest's and the alerts'
// together, however often forms name it, so the forms can't be used to fill a stranger's inbox. A form's body is
// at most MAX_FORM_BYTES. How often one IP address may post is for the firewall in front of CloudFront.
//
// Email: each is sent alone with SES's SendEmail, from the site's name at DIGEST_FROM or ALERTS_FROM (sender() in
// worker/alerts.js: a value that is a domain alone, "@alerts.example.org", gives each town its own address there,
// salem-ma@alerts.example.org). When another site in the bucket is for a town of the same name in another state
// (makeNamesakes(), from listHosts()), the name says the state: "Salem Publick (NH)".
// An email SES refuses because its recipient is on the account's suppression list is counted as to an address that
// can't be sent to again (inactive); any other error, throttling and MessageRejected (the content refused) included,
// as one to try again later (failed). SES usually takes a suppressed address's email and reports it as a bounce
// afterwards: those are handled from SES's bounce and complaint events (forms-events.mjs), not here. So that they
// can be, each email carries SES tags saying what it was: kind (digest-confirm, alerts-confirm, alert, digest), and
// the list (the digest's) or the town (the alerts'). The digest's sender must send each issue with the same
// configuration set and the tags kind "digest" and list.
//
// The logs never hold an email address or a token: an error is logged by its name and status, and the few
// messages that could quote either have them taken out (quiet()).
//
// makeForms({ env, store, getObject, listHosts, sendEmail, now, log }) takes the environment (below), the store
// (forms-store.mjs makeStore()), the sites bucket's reader (getObject(key, { bytes }): the object's body as a
// string, its first `bytes` only if given, or null if there is none), listHosts() (the hostnames with a folder
// under sites/; without it no town's name is taken to be shared), SES (sendEmail(input): SendEmail with that
// input), the clock and the log. forms-lambda.mjs gives it AWS's.
//
// Notices: with NOTIFY_TO set, a reader's first confirmation of a digest subscription or of a follow is told to that
// address in a short email (notice()): the reader's address, the site, and the list's confirmed count or the
// address followed. It's sent after the confirmation is kept, from DIGEST_FROM or ALERTS_FROM, and a notice that
// fails is logged and never fails the confirmation. Unset, none is sent.
//
// Environment: ORIGIN_SECRET (a secret), SITES_DOMAIN ("publick.org"), ALERTS_FROM, ALERTS_HOOK_SECRET and
// ALERTS_TOKEN_SECRET (as worker/alerts.js has them), DIGEST_FROM and DIGEST_TOKEN_SECRET (a secret), and
// optionally SES_CONFIGURATION_SET (the configuration set each email is sent with) and NOTIFY_TO (above).
import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";

import {
  CONFIRMS_PER_DAY, CONFIRM_PATH, FOLLOW_PATH, MANAGE_PATH, MAX_FOLLOWS, MENTIONS, PAGE as ALERTS_PAGE, SEND_PATH,
  UNCONFIRMED_DAYS, UNSUBSCRIBE_PATH, alertEmail, confirmEmail, followLabel, makeNamesakes, sender, slug, streetOf, townOf,
} from "../alerts.js";
import { blobPrefix } from "../blobs.js";
import { EMAIL, LANGUAGES, MAX_FORM_BYTES, SIGNUP_PATH, answerPrefix, tagName } from "../digest.js";
import { FORMAT } from "../sites.js";
import { epoch, followId, live } from "./forms-store.mjs";

export const ORIGIN_SECRET_HEADER = "x-publick-origin-secret";
export const HOST_HEADER = "x-publick-host";
export const DIGEST_CONFIRM_PATH = "/digest/confirm";
export const DIGEST_UNSUBSCRIBE_PATH = "/digest/unsubscribe";
// How long an instance reuses what it read of a site's manifest.
export const MANIFEST_TTL_MS = 30_000;
// How much of the sites' manifests an instance keeps, counted in the entries it keeps of them (a site's street
// feeds, mostly; a hostname with no site counts as one), the ones used longest ago making room.
export const MAX_CACHED_ENTRIES = 100_000;
// The most emails sent at once, and the most of a town's follows read at once.
const SENDING = 8;
const READING = 8;
const DELIVERIES_KEEP_DAYS = 30;
const DAY = 86_400;
// The alerts' languages, and what a follow may name (worker/alerts.js).
const ALERT_LANGUAGES = ["en"];
const NUMBER = /^\d{1,6}[A-Z]?$/;
const STREET = /^[A-Z0-9][A-Z0-9 ]{1,60}$/;
// A town's site is one name under SITES_DOMAIN: letters, digits and hyphens.
export const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
// The manifest's entries the forms read: the pages that say a site has a form, the street feeds a follow must
// name, the mentions alerts are sent from, and the digest's feed, which names the site.
const KEPT = /^(?:(?:[a-z]{2}\/)?digest\/(?:thanks|confirm)\/index\.html|alerts\/thanks\/index\.html|streets\/feeds\/[^/]+\.xml|streets\/mentions\.json|digest\/feed\.xml)$/;
const DIGEST_PAGE = "digest/thanks/index.html";
// The page a digest confirmation link opens: a site built before it was added takes no signups, so no link 404s.
const DIGEST_CONFIRM_PAGE = "digest/confirm/index.html";
const DIGEST_FEED = "digest/feed.xml";
const NO_STORE = { "Cache-Control": "no-store" };

// ---- Tokens -----------------------------------------------------------------

export const sha256 = (text) => createHash("sha256").update(String(text)).digest("hex");

const hmac = (secret, text) => createHmac("sha256", String(secret)).update(text).digest("base64url");

export const newToken = () => randomBytes(24).toString("base64url");

// A digest subscription's unsubscribe token: the same in every email to it, and good for that list alone.
export function digestToken(secret, list, email) {
  return hmac(secret, `${list}\n${email}`);
}

// An alerts reader's token, for their page and their unsubscribe link, as worker/alerts.js readerToken() makes it,
// so the links in emails it sent keep working.
export function readerToken(secret, email) {
  return hmac(secret, email);
}

// Two secrets compared in a time that doesn't depend on where they differ; an empty one matches nothing.
export function sameSecret(given, expected) {
  if (!given || !expected) return false;
  return timingSafeEqual(createHash("sha256").update(String(given)).digest(), createHash("sha256").update(String(expected)).digest());
}

// A message with email addresses and long tokens taken out, for the logs.
export function quiet(message) {
  return String(message).replace(/[^\s<>()",;:]+@[^\s<>()",;:]+/g, "[address]").replace(/[A-Za-z0-9_-]{24,}/g, "[token]");
}

// ---- Email ------------------------------------------------------------------

// A From with a name outside ASCII, which SES takes only as an RFC 2047 encoded word.
function encodeFrom(from) {
  const named = /^"(.*)" <([^<>]+)>$/.exec(from);
  if (!named || /^[\x20-\x7e]*$/.test(named[1])) return from;
  return `=?UTF-8?B?${Buffer.from(named[1]).toString("base64")}?= <${named[2]}>`;
}

// SES's SendEmail input for an email ({from, to, subject, text, html, unsubscribe}): the one-click unsubscribe's
// headers when it has an unsubscribe link.
// SES's tags: letters, digits, "_" and "-" only, so anything else in a value is dropped.
const tagValue = (value) => String(value).replace(/[^A-Za-z0-9_-]/g, "").slice(0, 255);

export function sesInput(email, configurationSet = "") {
  const data = (text) => ({ Data: text, Charset: "UTF-8" });
  return {
    FromEmailAddress: encodeFrom(email.from),
    Destination: { ToAddresses: [email.to] },
    Content: {
      Simple: {
        Subject: data(email.subject),
        Body: { Text: data(email.text), Html: data(email.html) },
        ...(email.unsubscribe ? {
          Headers: [{ Name: "List-Unsubscribe", Value: `<${email.unsubscribe}>` },
                    { Name: "List-Unsubscribe-Post", Value: "List-Unsubscribe=One-Click" }],
        } : {}),
      },
    },
    ...(configurationSet ? { ConfigurationSetName: configurationSet } : {}),
    ...(email.tags ? { EmailTags: Object.entries(email.tags).map(([Name, Value]) => ({ Name, Value: tagValue(Value) })) } : {}),
  };
}

// Whether an error from SES is its refusal of the recipient, who won't be sent to again (the account's suppression
// list): rather than its throttling, an outage, the sender's settings, or the content (MessageRejected), which say
// nothing about the reader.
export function recipientRefused(error) {
  return /suppression list/i.test(String(error?.message || ""));
}

export function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

export function digestConfirmEmail(site, origin, prefix, email, token) {
  const link = `${origin}${prefix}/digest/confirm/?t=${token}`;
  const text = `Confirm your email to get the ${site} weekly digest every Sunday: upcoming public meetings, and what was decided at recent ones.\n\n`
    + `Confirm my subscription: ${link}\n\nDidn't sign up? Ignore this email and you won't get anything from us.`;
  const html = `<p>Confirm your email to get the <strong>${escapeHtml(site)}</strong> weekly digest every Sunday: upcoming public meetings, and what was decided at recent ones.</p>`
    + `<p><a href="${escapeHtml(link)}">Confirm my subscription</a></p>`
    + `<p style="font-size:13px;color:#545c65">Didn't sign up? Ignore this email and you won't get anything from us.</p>`;
  return { to: email, subject: `Confirm your ${site} weekly digest`, text, html };
}

// ---- Answers ------------------------------------------------------------------

function plain(text, status, headers = {}) {
  return { statusCode: status, headers: { "Content-Type": "text/plain; charset=utf-8", ...NO_STORE, ...headers }, body: text };
}

function json(body, status = 200) {
  return { statusCode: status, headers: { "Content-Type": "application/json; charset=utf-8", ...NO_STORE }, body: JSON.stringify(body) };
}

function seeOther(location) {
  return { statusCode: 303, headers: { Location: location, ...NO_STORE }, body: "" };
}

// Strings in the order of their code units, as SQL's ORDER BY puts them (worker/alerts.js).
const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

const notAllowed = () => plain("Method not allowed", 405, { Allow: "GET, HEAD" });

// Runs work(item) for each item, at most `width` at once; the results in the items' order.
export async function pool(items, width, work) {
  const results = new Array(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      results[i] = await work(items[i]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(width, items.length) }, worker));
  return results;
}

function unescapeXml(text) {
  return text.replace(/&(lt|gt|quot|apos|amp|#\d+|#x[0-9a-f]+);/gi, (_, e) => {
    const named = { lt: "<", gt: ">", quot: '"', apos: "'", amp: "&" }[e.toLowerCase()];
    if (named) return named;
    return String.fromCodePoint(e[1].toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
  });
}

// ---- The handler ----------------------------------------------------------------

// A failure the function answers itself is logged with a line that starts "FAILED", which the infrastructure's
// alarm counts.
export function makeForms({ env, store, getObject, listHosts, sendEmail, now = () => new Date(), log = console.error }) {
  // Whether a site's town shares its name with another, whose emails' names then say the state (sender()).
  const namesake = listHosts ? makeNamesakes(listHosts, { now: () => now().getTime(), log }) : async () => false;
  const sites = new Map(); // host -> {site, at, weight}, used longest ago first
  let cachedEntries = 0;

  function keep(host, entry) {
    const old = sites.get(host);
    if (old) {
      sites.delete(host);
      cachedEntries -= old.weight;
    }
    while (sites.size && cachedEntries + entry.weight > MAX_CACHED_ENTRIES) {
      const [oldest, { weight }] = sites.entries().next().value;
      sites.delete(oldest);
      cachedEntries -= weight;
    }
    sites.set(host, entry);
    cachedEntries += entry.weight;
  }

  // What the forms read of a site's manifest: its format, domain, where its files are, and the entries in KEPT;
  // null for a hostname with no site. If the bucket can't be read, the site as read before is used.
  // fresh: read the bucket even if a recent read is kept (a send, which must see the build just published).
  async function siteOf(host, { fresh = false } = {}) {
    const at = now().getTime();
    const cached = sites.get(host);
    if (!fresh && cached && at - cached.at < MANIFEST_TTL_MS && at >= cached.at) {
      sites.delete(host);
      sites.set(host, cached);
      return cached.site;
    }
    let text;
    try {
      text = await getObject(`sites/${host}/current.json`);
    } catch (error) {
      if (cached) {
        log(`${host}: reading the manifest failed, using the one read before: ${quiet(error.message)}`);
        return cached.site;
      }
      throw error;
    }
    const manifest = text === null ? null : JSON.parse(text);
    if (manifest && manifest.format !== FORMAT) throw new Error(`${host}: manifest format ${manifest.format}, this reads ${FORMAT}`);
    let site = null;
    if (manifest) {
      const files = {};
      for (const [path, entry] of Object.entries(manifest.files || {})) if (KEPT.test(path)) files[path] = entry;
      site = { format: manifest.format, domain: manifest.domain, blobs: manifest.blobs, files };
    }
    keep(host, { site, at, weight: Math.max(1, Object.keys(site?.files || {}).length) });
    return site;
  }

  // A file of the site's build, by its manifest entry: its body (its first `bytes` if given), or null.
  function readFile(site, host, path, bytes) {
    const entry = site.files[path];
    if (!entry) return null;
    return getObject(`${blobPrefix(site, host)}${entry.blob}`, bytes ? { bytes } : {});
  }

  // The site's mentions.json (pipeline/mentions.py recent()), or null.
  async function readMentions(site, host) {
    const text = await readFile(site, host, MENTIONS);
    return text === null ? null : JSON.parse(text);
  }

  // The site's name, from its digest's feed (the channel's title is "<site name>: <the feed's name>"), or its host.
  async function digestSiteName(site, host) {
    try {
      const start = await readFile(site, host, DIGEST_FEED, 4096);
      const title = /<channel>\s*<title>([^<]*)<\/title>/.exec(start || "");
      if (title) return unescapeXml(title[1]).replace(/: [^:]*$/, "");
    } catch (error) {
      log(`${host}: reading the digest's feed for the site's name failed: ${quiet(error.message)}`);
    }
    return host;
  }

  // Sends emails ({from, to, subject, text, html, unsubscribe}), each alone: {failed, inactive}, the addresses SES
  // didn't take, to try again later, and those it refused, which won't be sent to again. accepted(email) is called
  // as SES takes each one; its failing is logged, and fails nothing.
  async function deliver(emails, what, accepted = async () => {}) {
    const failed = [], inactive = [];
    const errors = new Map();
    await pool(emails, SENDING, async (email) => {
      try {
        await sendEmail(sesInput(email, env.SES_CONFIGURATION_SET));
      } catch (error) {
        (recipientRefused(error) ? inactive : failed).push(email.to);
        const name = `${error?.name || "Error"} (HTTP ${error?.$metadata?.httpStatusCode ?? "none"})`;
        errors.set(name, (errors.get(name) || 0) + 1);
        return;
      }
      try {
        await accepted(email);
      } catch (error) {
        log(`${what}: an email was sent, but what it covered wasn't kept: ${error?.name || "Error"}`);
      }
    });
    // By the error's name alone: SES's message may quote an address, and the logs keep none.
    for (const [name, count] of errors) log(`FAILED ${what}: SES answered ${name} for ${count} of ${emails.length} emails`);
    return { failed, inactive };
  }

  // Tells NOTIFY_TO, if it's set, of a reader's confirmation: one email, its subject and text from make() (which may
  // read the store or the bucket). Nothing it does fails the confirmation: an error is logged by its name alone.
  async function notice(what, from, make) {
    if (!env.NOTIFY_TO || !from) return;
    try {
      const { subject, text } = await make();
      await sendEmail(sesInput({ from, to: env.NOTIFY_TO, subject, text, html: `<pre>${escapeHtml(text)}</pre>` },
                               env.SES_CONFIGURATION_SET));
    } catch (error) {
      log(`${what}: the notice wasn't sent: ${error?.name || "Error"} (HTTP ${error?.$metadata?.httpStatusCode ?? "none"})`);
    }
  }

  // The form a page of the site posted: its fields, or null if it didn't come from the site's own pages, isn't
  // URL-encoded, or is longer than MAX_FORM_BYTES.
  function formOf(request, origin) {
    if (request.headers.origin !== origin) return null;
    return fieldsOf(request);
  }

  function fieldsOf(request) {
    if (!/^application\/x-www-form-urlencoded\b/i.test(request.headers["content-type"] || "")) return null;
    if (Number(request.headers["content-length"] || 0) > MAX_FORM_BYTES || request.body.length > MAX_FORM_BYTES) return null;
    return new URLSearchParams(request.body.toString("utf8"));
  }

  // ---- The digest ------------------------------------------------------------

  // The answer to the signup form: on to the town's "check your email" page, or its "that didn't work" page, in
  // the language of the page the form was on, where the site has them in it (answerPrefix).
  async function subscribe(request, host, origin, site) {
    let prefix = "";
    const answer = (page) => seeOther(`${origin}${prefix}/digest/${page}/`);
    // Only the town's own pages post here.
    if (request.headers.origin !== origin) return plain("Forbidden", 403);
    const form = fieldsOf(request);
    if (!form) return answer("problem");
    prefix = answerPrefix(form.get("lang"), site);
    // A field people don't see, which bots fill in: answered as if done, and nothing sent.
    if (form.get("website")) return answer("thanks");
    const email = String(form.get("email") || "").trim().toLowerCase();
    if (email.length > 254 || !EMAIL.test(email)) return answer("problem");
    const lang = LANGUAGES.includes(form.get("lang")) ? form.get("lang") : LANGUAGES[0];
    if (!env.DIGEST_FROM || !env.DIGEST_TOKEN_SECRET) {
      log("Digest signup: DIGEST_FROM or DIGEST_TOKEN_SECRET isn't set.");
      return answer("problem");
    }
    const town = townOf(host);
    const list = tagName(town, lang);
    const at = now();
    const existing = await store.subscriber(list, email);
    if (existing && ["confirmed", "suppressed"].includes(existing.state)) return answer("thanks");
    // Asked to confirm enough today: answered as done, and nothing more sent.
    if (!(await store.takeConfirmation(email, at.toISOString().slice(0, 10), CONFIRMS_PER_DAY, epoch(at) + 2 * DAY))) {
      return answer("thanks");
    }
    const token = newToken();
    const saved = await store.saveSubscriber({ list, email, token: sha256(token), createdAt: at.toISOString(),
                                               expiresAt: epoch(at) + UNCONFIRMED_DAYS * DAY });
    if (!saved) return answer("thanks");
    const name = await digestSiteName(site, host);
    const message = { ...digestConfirmEmail(name, origin, prefix, email, token), from: sender({ ALERTS_FROM: env.DIGEST_FROM }, name, town, await namesake(host)),
                      tags: { kind: "digest-confirm", list } };
    const { failed, inactive } = await deliver([message], `Digest signup on ${host}`);
    // An address SES won't send to can't confirm: its request isn't kept.
    if (inactive.length) await store.removeSubscriber(list, email);
    return answer(failed.length || inactive.length ? "problem" : "thanks");
  }

  // The confirmation page's button: {ok, list}. The first time a subscription is confirmed, a notice.
  async function confirmSubscription(request, host, origin, site) {
    const token = formOf(request, origin)?.get("t");
    if (!token) return json({ ok: false }, 400);
    if (!env.DIGEST_TOKEN_SECRET) {
      log("Digest confirmation: DIGEST_TOKEN_SECRET isn't set.");
      return json({ ok: false }, 500);
    }
    const at = now();
    const item = await store.subscriberByToken(sha256(token));
    if (!item || !live(item, at) || !["unconfirmed", "confirmed"].includes(item.state)) return json({ ok: false }, 404);
    const unsubscribe = sha256(digestToken(env.DIGEST_TOKEN_SECRET, item.list, item.email));
    const confirmed = await store.confirmSubscriber(item.list, item.email, sha256(token), unsubscribe, at.toISOString());
    if (!confirmed) return json({ ok: false }, 404);
    if (confirmed.first) {
      await notice(`Digest confirmation on ${host}`, env.DIGEST_FROM && sender({ ALERTS_FROM: env.DIGEST_FROM }, "Publick", townOf(host)), async () => {
        const [name, count] = await Promise.all([digestSiteName(site, host), store.confirmedCount(item.list)]);
        const subject = `New digest subscriber: ${item.email}, ${name} (${count} confirmed)`;
        return { subject, text: `${subject}\n\nList: ${item.list}\nSite: ${origin}` };
      });
    }
    return json({ ok: true, list: item.list });
  }

  // The unsubscribe page's button, and a mail app's one-click unsubscribe (RFC 8058), which has no Origin: the
  // token and list in the query, or else in the form.
  async function unsubscribeDigest(request) {
    const fields = request.query.get("m") ? request.query : fieldsOf(request);
    const token = fields?.get("m");
    if (!token) return plain("Not found", 404);
    const item = await store.subscriberByUnsubscribe(sha256(token));
    // The list named, if any, must be the token's.
    const list = fields.get("l");
    if (item && (!list || list === item.list)) await store.unsubscribeSubscriber(item.list, item.email);
    return plain("Unsubscribed.", 200);
  }

  // ---- Alerts ----------------------------------------------------------------

  async function saveReaderToken(email) {
    const token = readerToken(env.ALERTS_TOKEN_SECRET, email);
    await store.saveReader(email, sha256(token));
    return token;
  }

  async function follow(request, host, origin, site) {
    const answer = (page) => seeOther(`${origin}/alerts/${page}/`);
    const fields = formOf(request, origin);
    if (!fields) return answer("problem");
    if (fields.get("website")) return answer("thanks");
    const email = String(fields.get("email") || "").trim().toLowerCase();
    const number = String(fields.get("number") || "").trim().toUpperCase();
    const street = String(fields.get("street") || "").trim().toUpperCase();
    const lang = ALERT_LANGUAGES.includes(fields.get("lang")) ? fields.get("lang") : ALERT_LANGUAGES[0];
    // With a house number, that address; without, the whole street.
    if (email.length > 254 || !EMAIL.test(email) || (number && !NUMBER.test(number)) || !STREET.test(street)) return answer("problem");
    // A street the documents name: one with a feed.
    if (!site.files[`streets/feeds/${slug(street)}.xml`]) return answer("problem");
    if (!env.ALERTS_FROM || !env.ALERTS_TOKEN_SECRET) {
      log("Alerts: ALERTS_FROM or ALERTS_TOKEN_SECRET isn't set.");
      return answer("problem");
    }
    const at = now();
    const town = townOf(host);
    const kind = number ? "address" : "street";
    const key = number ? `${number} ${street}` : street;
    const row = await store.follow(email, town, kind, key);
    if (row?.confirmed_at) return answer("thanks");
    if (!live(row, at)) {
      const follows = (await store.follows(email)).filter((f) => live(f, at));
      if (follows.length >= MAX_FOLLOWS) return answer("problem");
    }
    // Asked to confirm enough today: answered as done, and nothing more sent.
    if (!(await store.takeConfirmation(email, at.toISOString().slice(0, 10), CONFIRMS_PER_DAY, epoch(at) + 2 * DAY))) {
      return answer("thanks");
    }
    const token = newToken();
    const saved = await store.saveFollow({ email, town, kind, key, lang, token: sha256(token), createdAt: at.toISOString(),
                                           expiresAt: epoch(at) + UNCONFIRMED_DAYS * DAY });
    if (!saved) return answer("thanks");
    const mentions = await readMentions(site, host).catch(() => null);
    const name = mentions?.site || host;
    // worker/alerts.js's email, without the footer's postal address.
    const message = { ...confirmEmail({}, name, origin, email, followLabel(kind, key), token),
                      from: sender({ ALERTS_FROM: env.ALERTS_FROM }, name, town, await namesake(host)), tags: { kind: "alerts-confirm", town } };
    const { failed, inactive } = await deliver([message], `Alerts on ${host}`);
    // An address SES won't send to can't confirm: its follows aren't kept.
    if (inactive.length) {
      for (const f of await store.follows(email)) if (!f.confirmed_at) await store.removeFollow(email, f.follow);
    }
    return answer(failed.length || inactive.length ? "problem" : "thanks");
  }

  // A follow's confirmation: the first time, a notice.
  async function confirmFollow(request, host, origin, site) {
    const token = formOf(request, origin)?.get("t");
    if (!token) return json({ ok: false }, 400);
    const at = now();
    const row = await store.followByToken(sha256(token));
    if (!row || !live(row, at)) return json({ ok: false }, 404);
    const confirmed = await store.confirmFollow(row.email, row.follow, sha256(token), at.toISOString());
    if (!confirmed) return json({ ok: false }, 404);
    if (confirmed.first) {
      await notice(`Alerts confirmation on ${host}`, env.ALERTS_FROM && sender({ ALERTS_FROM: env.ALERTS_FROM }, "Publick", row.town), async () => {
        const mentions = await readMentions(site, host).catch(() => null);
        const subject = `New alert follower: ${row.email}, ${mentions?.site || host}, ${followLabel(row.kind, row.key)}`;
        return { subject, text: `${subject}\n\nTown: ${row.town}\nSite: ${origin}` };
      });
    }
    return json({ ok: true, key: row.key, name: followLabel(row.kind, row.key) });
  }

  // The reader's page: {follows: [{town, key, name}]}, after removing one ("remove": "<town>|<key>") or every one
  // ("remove": "all").
  async function manage(request, origin) {
    const fields = formOf(request, origin);
    const token = fields?.get("m");
    if (!token) return json({ ok: false }, 400);
    const email = await store.reader(sha256(token));
    if (!email) return json({ ok: false }, 404);
    const remove = String(fields.get("remove") || "");
    if (remove === "all") {
      await store.forget(email);
    } else if (remove) {
      const [town, key] = remove.split("|");
      if (town && key) for (const kind of ["address", "street"]) await store.removeFollow(email, followId(town, kind, key));
    }
    const follows = (await store.follows(email)).filter((f) => f.confirmed_at)
      .sort((a, b) => order(a.town, b.town) || order(a.kind, b.kind) || order(a.key, b.key));
    // A reader who follows nothing has no token kept: a send makes it again if they confirm another.
    if (remove && remove !== "all" && !follows.length) await store.removeReader(email);
    return json({ ok: true, follows: follows.map((f) => ({ town: f.town, key: f.key, name: followLabel(f.kind, f.key) })) });
  }

  // One-click unsubscribe (RFC 8058): a mail app posts "List-Unsubscribe=One-Click" here, with no Origin.
  async function unsubscribeAlerts(request) {
    const token = request.query.get("m");
    if (!token) return plain("Not found", 404);
    const email = await store.reader(sha256(token));
    if (email) await store.forget(email);
    return plain("Unsubscribed.", 200);
  }

  // After a town's site is published: emails each reader the new mentions of what they follow (worker/alerts.js
  // send()). What a send did: {sent, failed, mentions, skipped?}.
  async function send(request, host, origin, site) {
    const auth = (request.headers.authorization || "").replace(/^Bearer\s+/i, "");
    if (!sameSecret(auth, env.ALERTS_HOOK_SECRET)) return json({ ok: false }, 403);
    if (!env.ALERTS_FROM || !env.ALERTS_TOKEN_SECRET) {
      log("Alerts: ALERTS_FROM or ALERTS_TOKEN_SECRET isn't set.");
      return json({ ok: false, error: "not configured" }, 500);
    }
    const at = now();
    const town = townOf(host);
    const today = at.toISOString().slice(0, 10);
    const last = await store.lastSend(town);
    if (last?.day === today) return json({ ok: true, skipped: "sent today", sent: 0 });
    const mentions = await readMentions(site, host);
    if (!mentions) return json({ ok: false, error: "no mentions.json" }, 404);
    // The first send starts from now: what came before was there when the reader followed it.
    const through = last?.through || at.toISOString();
    // Times are compared as times: a document's carries its town's offset ("-05:00"), a send's is UTC.
    const after = Date.parse(through);
    const fresh = mentions.mentions.filter((m) => Date.parse(m.posted) > after && (m.addresses?.length || m.streets?.length));
    const newest = new Date(Math.max(after, ...mentions.mentions.map((m) => Date.parse(m.posted)))).toISOString();
    if (!fresh.length) {
      await store.sendThrough(town, newest);
      return json({ ok: true, sent: 0, mentions: 0 });
    }
    // Each mention by the addresses it names, and by its streets: every address's street, exactly ("62 NORTH MAIN ST"
    // is on NORTH MAIN ST, not MAIN ST), and a mention's streets with no house number.
    const byKey = { address: new Map(), street: new Map() };
    const add = (kind, key, m) => byKey[kind].set(key, [...new Set([...(byKey[kind].get(key) || []), m])]);
    for (const m of fresh) {
      for (const key of m.addresses || []) { add("address", key, m); add("street", streetOf(key), m); }
      for (const street of m.streets || []) add("street", street, m);
    }
    // Each reader's mentions, once each, however many of their follows name it: the readers of each key, by its index.
    const keys = ["address", "street"].flatMap((kind) => [...byKey[kind].keys()].map((key) => ({ kind, key })));
    const followers = await pool(keys, READING, ({ kind, key }) => store.followers(town, kind, key));
    const readers = new Map();
    keys.forEach(({ kind, key }, i) => {
      for (const email of followers[i]) {
        const items = readers.get(email) || new Map();
        for (const mention of byKey[kind].get(key)) if (!items.has(mention)) items.set(mention, { kind, key, mention });
        readers.set(email, items);
      }
    });
    const name = mentions.site || host;
    const from = sender({ ALERTS_FROM: env.ALERTS_FROM }, name, town, await namesake(host));
    const keepUntil = epoch(at) + DELIVERIES_KEEP_DAYS * DAY;
    let held = 0;
    const emails = (await pool([...readers], READING, async ([email, found]) => {
      // The town's `through` moves on only when a whole send has: the send after one that stopped partway (some
      // emails failed, or the Lambda ran out of time) starts where that one did. So each reader is sent only the
      // mentions newer than the newest they've been sent, which is kept as SES takes each email. A reader with
      // none kept (not sent to since it was) goes by the town's `through` alone.
      const had = await store.alertsThrough(email, town, at);
      const since = had ? Math.max(after, Date.parse(had)) : after;
      const items = [...found.values()].filter(({ mention }) => Date.parse(mention.posted) > since)
        .sort((a, b) => Date.parse(b.mention.posted) - Date.parse(a.mention.posted));
      if (!items.length) return null;
      // Recorded before it's sent: a send tried again the same day, or another at once, skips whoever has it. One
      // skipped still has mentions they haven't been sent (a send that ran out of time recorded them, or one going
      // on now hasn't sent them yet), so the town's `through` stays where it is, and tomorrow's send has them.
      if (!(await store.recordDelivery(email, town, today, keepUntil))) {
        held += 1;
        return null;
      }
      const token = await saveReaderToken(email);
      // worker/alerts.js's email, without the footer's postal address.
      return { ...alertEmail({}, name, origin, email, items, `${origin}/alerts/manage/?m=${token}`, `${origin}${UNSUBSCRIBE_PATH}?m=${token}`), from,
               tags: { kind: "alert", town } };
    })).filter(Boolean);
    const { failed, inactive } = await deliver(emails, `Alerts for ${town}`,
                                               (email) => store.alertsSent(email.to, town, newest, keepUntil));
    // A reader SES won't send to again (a bounce for good, a complaint): their alerts stop, and everything about
    // them is deleted.
    for (const email of inactive) await store.forget(email);
    if (inactive.length) log(`Alerts for ${town}: ${inactive.length} readers SES won't send to were removed`);
    if (failed.length) {
      // Taken back, so the next publish tries them again.
      for (const email of failed) await store.removeDelivery(email, town, today);
      log(`FAILED alerts for ${town}: ${failed.length} of ${emails.length} emails weren't accepted; tried again on the next publish`);
      return json({ ok: false, sent: emails.length - failed.length - inactive.length, failed: failed.length, removed: inactive.length }, 502);
    }
    const done = { ok: true, sent: emails.length - inactive.length, removed: inactive.length, mentions: fresh.length };
    if (held) {
      log(`Alerts for ${town}: ${held} readers recorded today by an earlier send weren't sent its mentions; sent tomorrow`);
      return json({ ...done, held });
    }
    await store.sent(town, newest, today);
    return json(done);
  }

  // ---- Routing ----------------------------------------------------------------

  // Each path, with the page a site must have for it (none: any site, or none at all, as an unsubscribe is
  // always taken).
  const ROUTES = {
    [SIGNUP_PATH]: { page: DIGEST_PAGE, also: DIGEST_CONFIRM_PAGE, run: (r, host, origin, site) => subscribe(r, host, origin, site) },
    [DIGEST_CONFIRM_PATH]: { page: DIGEST_PAGE, run: (r, host, origin, site) => confirmSubscription(r, host, origin, site) },
    [DIGEST_UNSUBSCRIBE_PATH]: { page: null, run: (r) => unsubscribeDigest(r) },
    [FOLLOW_PATH]: { page: ALERTS_PAGE, run: (r, host, origin, site) => follow(r, host, origin, site) },
    [CONFIRM_PATH]: { page: ALERTS_PAGE, run: (r, host, origin, site) => confirmFollow(r, host, origin, site) },
    [MANAGE_PATH]: { page: ALERTS_PAGE, run: (r, host, origin) => manage(r, origin) },
    [UNSUBSCRIBE_PATH]: { page: null, run: (r) => unsubscribeAlerts(r) },
    [SEND_PATH]: { page: ALERTS_PAGE, fresh: true, run: (r, host, origin, site) => send(r, host, origin, site) },
  };

  async function route(event) {
    const headers = {};
    for (const [name, value] of Object.entries(event.headers || {})) headers[name.toLowerCase()] = String(value);
    // Only CloudFront: the function's URL takes requests from anyone.
    if (!sameSecret(headers[ORIGIN_SECRET_HEADER], env.ORIGIN_SECRET)) return plain("Forbidden", 403);
    const host = String(headers[HOST_HEADER] || "").toLowerCase();
    const domain = String(env.SITES_DOMAIN || "").toLowerCase();
    if (!domain || !host.endsWith(`.${domain}`) || !LABEL.test(host.slice(0, -domain.length - 1))) return plain("Forbidden", 403);
    const method = event.requestContext?.http?.method || "";
    if (method !== "POST") return plain("Method not allowed", 405, { Allow: "POST" });
    const path = event.rawPath || "/";
    const known = Object.hasOwn(ROUTES, path) ? ROUTES[path] : null;
    if (!known) return plain("Not found", 404);
    let site = null;
    if (known.page) {
      site = await siteOf(host, { fresh: Boolean(known.fresh) });
      // As the Worker answers a POST to a site without the form: it takes none there.
      if (!site?.files[known.page] || (known.also && !site.files[known.also])) return notAllowed();
    }
    const body = event.body ? Buffer.from(event.body, event.isBase64Encoded ? "base64" : "utf8") : Buffer.alloc(0);
    const request = { headers, body, query: new URLSearchParams(event.rawQueryString || "") };
    return known.run(request, host, `https://${host}`, site);
  }

  return async function handler(event) {
    try {
      return await route(event);
    } catch (error) {
      // The bucket or the store failing: a plain 503, which CloudFront passes on.
      log(`FAILED ${event?.rawPath}: ${error?.name || "Error"}: ${quiet(error?.stack || error?.message || error)}`);
      return plain("This is temporarily unavailable. Please try again in a minute.", 503, { "Retry-After": "60" });
    }
  };
}
