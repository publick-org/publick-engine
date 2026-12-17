// Run with: node --test worker/edge/forms.test.js
//
// The forms' Lambda (forms.mjs) with its store (forms-store.mjs) over an in-memory DynamoDB made from the tables
// forms-store.mjs describes: their keys, their indexes' keys and projections, and the expressions the store
// writes, which it checks as DynamoDB does (an attribute named but not used is an error, an index can't be read
// consistently, and nothing scans). SES and the sites bucket are fakes too. The alerts' cases are
// worker/alerts.test.js's, asked of the Lambda. And the form behaviors' viewer function (forms-viewer.js).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { beforeEach, test } from "node:test";

import { CONFIRMS_PER_DAY, MAX_FOLLOWS, UNCONFIRMED_DAYS } from "../alerts.js";
import { MAX_FORM_BYTES } from "../digest.js";
import { digestToken, makeForms, readerToken, recipientRefused, sesInput, sha256 } from "./forms.mjs";
import { RESERVE_MS, TEST_MAX, makeDigestSender } from "./digest-sender.mjs";
import { makeEvents, readEvent } from "./forms-events.mjs";
import { TABLES, epoch, makeStore, tableNames } from "./forms-store.mjs";

// ---- DynamoDB, in memory ------------------------------------------------------

class FakeDynamo {
  constructor(env) {
    this.tables = new Map();
    for (const table of Object.values(TABLES)) this.tables.set(env[table.env], { ...table, items: new Map() });
    this.calls = [];
  }

  table(name) {
    const table = this.tables.get(name);
    if (!table) throw new Error(`no table ${name}`);
    return table;
  }

  // Every item of a table (by its own name in TABLES), for the tests to look at.
  items(name) {
    return [...this.table(env[TABLES[name].env]).items.values()].map((item) => ({ ...item }));
  }

  id(table, key) {
    assert.deepEqual(Object.keys(key).sort(), [...table.key].sort(), "a key names the table's key attributes alone");
    return JSON.stringify(table.key.map((k) => key[k]));
  }

  // DynamoDB refuses an expression's attribute names or values that none of its expressions use.
  checkUsed(input, ...expressions) {
    const text = expressions.filter(Boolean).join(" ");
    for (const name of Object.keys(input.ExpressionAttributeNames || {})) assert.ok(text.includes(name), `${name} unused`);
    for (const value of Object.keys(input.ExpressionAttributeValues || {})) {
      assert.ok(new RegExp(`${value}\\b`).test(text), `${value} unused`);
    }
  }

  attribute(input, token) {
    return token.startsWith("#") ? input.ExpressionAttributeNames[token] : token;
  }

  value(input, token) {
    assert.ok(Object.hasOwn(input.ExpressionAttributeValues || {}, token), `no value ${token}`);
    return input.ExpressionAttributeValues[token];
  }

  // A condition with ORs of ANDs of comparisons and attribute_(not_)exists().
  holds(input, expression, item) {
    if (!expression) return true;
    return expression.split(/\s+OR\s+/).some((all) => all.split(/\s+AND\s+/).every((atom) => {
      let m = /^attribute_(not_)?exists\((\S+)\)$/.exec(atom.trim());
      if (m) {
        const has = Boolean(item) && Object.hasOwn(item, this.attribute(input, m[2]));
        return m[1] ? !has : has;
      }
      m = /^(\S+)\s*(=|<>|<=|>=|<|>)\s*(:\w+)$/.exec(atom.trim());
      if (!m) throw new Error(`the fake doesn't read ${atom}`);
      const a = item?.[this.attribute(input, m[1])], b = this.value(input, m[3]);
      if (a === undefined) return false;
      return { "=": a === b, "<>": a !== b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b }[m[2]];
    }));
  }

  async get(input) {
    this.calls.push(["get", input]);
    const table = this.table(input.TableName);
    const item = table.items.get(this.id(table, input.Key));
    return { Item: item ? structuredClone(item) : undefined };
  }

  async put(input) {
    this.calls.push(["put", input]);
    this.checkUsed(input, input.ConditionExpression);
    const table = this.table(input.TableName);
    const key = Object.fromEntries(table.key.map((k) => [k, input.Item[k]]));
    const id = this.id(table, key);
    if (!this.holds(input, input.ConditionExpression, table.items.get(id))) throw conditionFailed();
    table.items.set(id, structuredClone(input.Item));
    return {};
  }

  async delete(input) {
    this.calls.push(["delete", input]);
    this.checkUsed(input, input.ConditionExpression);
    const table = this.table(input.TableName);
    const id = this.id(table, input.Key);
    if (!this.holds(input, input.ConditionExpression, table.items.get(id))) throw conditionFailed();
    table.items.delete(id);
    return {};
  }

  async update(input) {
    this.calls.push(["update", input]);
    this.checkUsed(input, input.UpdateExpression, input.ConditionExpression);
    const table = this.table(input.TableName);
    const id = this.id(table, input.Key);
    const old = table.items.get(id);
    if (!this.holds(input, input.ConditionExpression, old)) throw conditionFailed();
    const item = structuredClone(old || input.Key);
    const parts = input.UpdateExpression.split(/\b(SET|REMOVE|ADD)\b/).map((p) => p.trim()).filter(Boolean);
    for (let i = 0; i < parts.length; i += 2) {
      for (const clause of parts[i + 1].split(/,(?![^(]*\))/).map((c) => c.trim())) {
        if (parts[i] === "REMOVE") {
          delete item[this.attribute(input, clause)];
        } else if (parts[i] === "ADD") {
          const [name, value] = clause.split(/\s+/);
          item[this.attribute(input, name)] = (item[this.attribute(input, name)] || 0) + this.value(input, value);
        } else {
          const [, name, rhs] = /^(\S+)\s*=\s*(.+)$/.exec(clause);
          const ifNot = /^if_not_exists\((\S+),\s*(:\w+)\)$/.exec(rhs);
          if (ifNot) item[this.attribute(input, name)] = item[this.attribute(input, ifNot[1])] ?? this.value(input, ifNot[2]);
          else item[this.attribute(input, name)] = this.value(input, rhs);
        }
      }
    }
    table.items.set(id, item);
    return input.ReturnValues === "ALL_OLD" && old ? { Attributes: structuredClone(old) } : {};
  }

  async query(input) {
    this.calls.push(["query", input]);
    this.checkUsed(input, input.KeyConditionExpression, input.FilterExpression, input.ProjectionExpression);
    const table = this.table(input.TableName);
    const index = input.IndexName ? table.indexes?.[input.IndexName] : null;
    if (input.IndexName) {
      assert.ok(index, `no index ${input.IndexName}`);
      // DynamoDB refuses a consistent read of a global secondary index.
      assert.ok(!input.ConsistentRead, "a consistent read of an index");
    }
    const m = /^(\S+) = (:\w+)$/.exec(input.KeyConditionExpression);
    assert.ok(m, `the fake doesn't read ${input.KeyConditionExpression}`);
    const partition = (index || table).key[0];
    assert.equal(this.attribute(input, m[1]), partition, "a query by the partition key");
    const wanted = this.value(input, m[2]);
    let items = [...table.items.values()].filter((item) => item[partition] === wanted);
    if (!index && table.key[1]) items.sort((a, b) => (a[table.key[1]] < b[table.key[1]] ? -1 : 1));
    if (input.ExclusiveStartKey) {
      const after = items.findIndex((item) => this.id(table, pick(item, table.key)) === this.id(table, pick(input.ExclusiveStartKey, table.key)));
      items = items.slice(after + 1);
    }
    let last;
    if (input.Limit && items.length > input.Limit) {
      items = items.slice(0, input.Limit);
      last = pick(items.at(-1), [...table.key, ...(index ? index.key : [])]);
    }
    items = items.filter((item) => this.holds(input, input.FilterExpression, item));
    if (input.Select === "COUNT") return { Count: items.length, ...(last ? { LastEvaluatedKey: last } : {}) };
    if (index && index.project !== "ALL") items = items.map((item) => pick(item, [...table.key, ...index.key, ...index.project]));
    if (input.ProjectionExpression) {
      items = items.map((item) => pick(item, input.ProjectionExpression.split(/,\s*/).map((a) => this.attribute(input, a))));
    }
    return { Items: structuredClone(items), ...(last ? { LastEvaluatedKey: last } : {}) };
  }
}

function pick(item, attributes) {
  return Object.fromEntries(attributes.filter((a) => Object.hasOwn(item, a)).map((a) => [a, item[a]]));
}

function conditionFailed() {
  const error = new Error("The conditional request failed");
  error.name = "ConditionalCheckFailedException";
  return error;
}

// ---- The site, SES, and the Lambda ----------------------------------------------

const HOST = "salem-ma.publick.org";
const ORIGIN = `https://${HOST}`;
const SECRET = "origin-secret";
const HOOK = "hook-secret";

const MENTIONS = (mentions) => JSON.stringify({ format: 1, site: "Salem Publick", days: 30, mentions });

function mention(posted, addresses, extra = {}) {
  return {
    addresses, names: addresses.map((a) => a.replace(/ ST$/, " Street").replace(/^(\d+) (\w)(\w*)/, (_, n, a1, rest) => `${n} ${a1}${rest.toLowerCase()}`)),
    streets: [], board: "Planning Board", kind: "agenda", date: posted.slice(0, 10), url: "/meetings/2026-11-05-planning-board/",
    posted, address: addresses[0], line: `A site plan at ${addresses[0]}`, ...extra,
  };
}

function manifest(extra = {}) {
  return {
    format: 1, domain: HOST, build: "b1",
    files: {
      "index.html": { blob: "home" },
      "alerts/thanks/index.html": { blob: "thanks" },
      "digest/thanks/index.html": { blob: "digest-thanks" },
      "digest/confirm/index.html": { blob: "digest-confirm" },
      "digest/feed.xml": { blob: "feed" },
      "streets/feeds/main-st.xml": { blob: "feed-main" },
      "streets/feeds/high-st.xml": { blob: "feed-high" },
      "streets/mentions.json": { blob: "mentions" },
      ...extra,
    },
  };
}

let env, db, store, handler, objects, mentionsJson, sent, refuse, now, logged, hosts;

function lambda() {
  return makeForms({
    env, store, now: () => now, log: (message) => logged.push(message),
    getObject: async (key) => (key === "blobs/mentions" ? mentionsJson : objects[key] ?? null),
    listHosts: async () => hosts,
    sendEmail: async (input) => {
      sent.push(input);
      const error = refuse(input);
      if (error) throw error;
      return { MessageId: `m${sent.length}` };
    },
  });
}

beforeEach(() => {
  env = {
    ORIGIN_SECRET: SECRET, SITES_DOMAIN: "publick.org",
    ALERTS_FROM: "alerts@alerts.example.org", ALERTS_HOOK_SECRET: HOOK, ALERTS_TOKEN_SECRET: "token-secret",
    ALERTS_MAILING_ADDRESS: "PO Box 1, Salem, MA",
    DIGEST_FROM: "digest@digest.example.org", DIGEST_TOKEN_SECRET: "digest-secret",
    FOLLOWS_TABLE: "follows", READERS_TABLE: "readers", SENDS_TABLE: "sends", DELIVERIES_TABLE: "deliveries",
    SUBSCRIBERS_TABLE: "subscribers",
  };
  db = new FakeDynamo(env);
  store = makeStore({ db, tables: tableNames(env) });
  objects = {
    [`sites/${HOST}/current.json`]: JSON.stringify(manifest()),
    "blobs/feed": '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n<title>Salem Publick: Weekly digest</title>',
  };
  mentionsJson = MENTIONS([]);
  sent = [];
  refuse = () => null;
  now = new Date("2026-11-05T12:00:00Z");
  logged = [];
  hosts = [HOST, "gloucester-ma.publick.org"];
  handler = lambda();
});

function event(path, { method = "POST", body = "", headers = {}, query = "", base64 = false } = {}) {
  const all = {
    "content-type": "application/x-www-form-urlencoded", origin: ORIGIN, "x-publick-host": HOST,
    "x-publick-origin-secret": SECRET, ...headers,
  };
  for (const name of Object.keys(all)) if (all[name] === undefined) delete all[name];
  return {
    version: "2.0", rawPath: path, rawQueryString: query, headers: all, isBase64Encoded: base64,
    body: base64 ? Buffer.from(body).toString("base64") : body,
    requestContext: { http: { method, path, sourceIp: "203.0.113.9" } },
  };
}

const post = (path, fields, headers = {}) => handler(event(path, { body: new URLSearchParams(fields).toString(), headers }));
const location = (answer) => answer.headers.Location;
const body = (answer) => JSON.parse(answer.body);
const to = (message) => message.Destination.ToAddresses[0];
const text = (message) => message.Content.Simple.Body.Text.Data;
const subject = (message) => message.Content.Simple.Subject.Data;
const header = (message, name) => message.Content.Simple.Headers?.find((h) => h.Name === name)?.Value;
// The first link with a token in a message's text: its origin and path.
const linkAt = (message) => {
  const url = new URL(text(message).match(/https:\/\/\S+\?t=\S+/)[0]);
  return `${url.origin}${url.pathname}`;
};
const linkToken = (message, path) => new URL(text(message).match(new RegExp(`https:\\S+${path}\\S+`))[0]).searchParams.get("t");

function sesError(name, status = 400, message = "refused") {
  const error = new Error(message);
  error.name = name;
  error.$metadata = { httpStatusCode: status };
  return error;
}

// ---- Alerts (worker/alerts.test.js's cases) ------------------------------------

const followForm = (fields = {}) => post("/alerts/follow", { email: "Reader@Example.org", number: "62", street: "MAIN ST", lang: "en", ...fields });

async function followAndConfirm(email, number = "62", street = "MAIN ST") {
  await followForm({ email, number, street });
  const answer = await post("/alerts/confirm", { t: linkToken(sent.at(-1), "confirm") });
  assert.equal(answer.statusCode, 200);
}

const follows = () => db.items("follows");

test("a follow is kept unconfirmed and the address is asked to confirm", async () => {
  const answer = await followForm();
  assert.equal(answer.statusCode, 303);
  assert.equal(location(answer), `${ORIGIN}/alerts/thanks/`);
  const [row] = follows();
  assert.deepEqual([row.email, row.town, row.kind, row.key, row.confirmed_at], ["reader@example.org", "salem-ma", "address", "62 MAIN ST", undefined]);
  assert.equal(row.follow, "salem-ma#address#62 MAIN ST");
  // Deleted by DynamoDB's TTL if it isn't confirmed.
  assert.equal(row.expires_at, epoch(now) + UNCONFIRMED_DAYS * 86_400);
  assert.equal(sent.length, 1);
  assert.equal(to(sent[0]), "reader@example.org");
  assert.equal(subject(sent[0]), "Confirm your alerts for 62 Main St");
  // From the site's name, from mentions.json.
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick" <alerts@alerts.example.org>');
  // No configuration set unless one is named, and no postal address.
  assert.equal(sent[0].ConfigurationSetName, undefined);
  assert.doesNotMatch(text(sent[0]), /PO Box/);
  // The link's token is stored only as its hash.
  const token = linkToken(sent[0], "confirm");
  assert.equal(linkAt(sent[0]), `${ORIGIN}/alerts/confirm/`);
  assert.equal(row.token, sha256(token));
  assert.ok(!JSON.stringify(follows()).includes(token));
});

test("a follow that can't be taken gets the same answers and sends nothing", async () => {
  const problem = async (answer) => location(await answer);
  // Another site's page, a street the documents don't name, a bad number, a bad address.
  assert.equal(await problem(post("/alerts/follow", { email: "a@b.org", number: "1", street: "MAIN ST" }, { origin: "https://evil.example" })), `${ORIGIN}/alerts/problem/`);
  assert.equal(await problem(followForm({ street: "ELM ST" })), `${ORIGIN}/alerts/problem/`);
  assert.equal(await problem(followForm({ number: "12; DROP" })), `${ORIGIN}/alerts/problem/`);
  assert.equal(await problem(followForm({ email: "not an address" })), `${ORIGIN}/alerts/problem/`);
  // The hidden field bots fill in: answered as done, and nothing kept or sent.
  assert.equal(await problem(followForm({ website: "spam" })), `${ORIGIN}/alerts/thanks/`);
  assert.equal(sent.length, 0);
  assert.equal(follows().length, 0);
});

test("an address follows at most MAX_FOLLOWS, and a confirmed follow isn't asked again", async () => {
  // A day apart, so the day's limit on confirmation emails doesn't stop them.
  for (let n = 1; n <= MAX_FOLLOWS; n++) {
    now = new Date(Date.UTC(2026, 9, n, 12));
    await followAndConfirm("reader@example.org", String(n));
  }
  now = new Date(Date.UTC(2026, 9, MAX_FOLLOWS + 1, 12));
  const over = await followForm({ number: "999" });
  assert.equal(location(over), `${ORIGIN}/alerts/problem/`);
  assert.equal(follows().length, MAX_FOLLOWS);
  db = new FakeDynamo(env);
  store = makeStore({ db, tables: tableNames(env) });
  handler = lambda();
  sent = [];
  await followAndConfirm("reader@example.org");
  await followForm();
  assert.equal(sent.length, 1);
});

test("an address gets at most CONFIRMS_PER_DAY confirmation emails a day", async () => {
  now = new Date("2026-11-07T10:00:00Z");
  for (let n = 0; n < CONFIRMS_PER_DAY + 3; n++) {
    const answer = await followForm({ number: String(n + 1) });
    assert.equal(location(answer), `${ORIGIN}/alerts/thanks/`);
  }
  assert.equal(sent.length, CONFIRMS_PER_DAY);
  now = new Date("2026-11-08T11:00:00Z");
  await followForm({ number: "99" });
  assert.equal(sent.length, CONFIRMS_PER_DAY + 1);
  // The same follow asked for again and again counts each time.
  now = new Date("2026-11-09T11:00:00Z");
  for (let n = 0; n < CONFIRMS_PER_DAY + 3; n++) await followForm({ number: "7" });
  assert.equal(sent.length, 2 * CONFIRMS_PER_DAY + 1);
});

test("confirming takes the button's post, and an unknown token confirms nothing", async () => {
  await followAndConfirm("reader@example.org");
  const [row] = follows();
  assert.ok(row.confirmed_at);
  // Confirmed, it's kept: no longer deleted by the TTL.
  assert.equal(row.expires_at, undefined);
  const unknown = await post("/alerts/confirm", { t: "nope" });
  assert.equal(unknown.statusCode, 404);
  // Not from the site's own page.
  assert.equal((await post("/alerts/confirm", { t: "nope" }, { origin: "https://evil.example" })).statusCode, 400);
});

const hook = (secret = HOOK) => handler(event("/alerts/send", { headers: { authorization: `Bearer ${secret}`, origin: undefined, "content-type": undefined } }));
const sendAt = async (when, secret) => {
  now = new Date(when);
  return hook(secret);
};

test("a send emails each reader once, with what they follow, and not again that day", async () => {
  await followAndConfirm("one@example.org", "62");
  await followAndConfirm("one@example.org", "7", "HIGH ST");
  await followAndConfirm("two@example.org", "62");
  await followForm({ email: "unconfirmed@example.org" });
  sent = [];
  assert.equal((await sendAt("2026-11-06T10:00:00Z", "wrong")).statusCode, 403);
  // The first send starts from now: mentions already there aren't news.
  mentionsJson = MENTIONS([mention("2026-11-05T09:00:00-05:00", ["62 MAIN ST"])]);
  let answer = body(await sendAt("2026-11-06T10:00:00Z"));
  assert.deepEqual([answer.sent, sent.length], [0, 0]);
  mentionsJson = MENTIONS([
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST", "64 MAIN ST"]),
    mention("2026-11-07T04:00:00-05:00", ["7 HIGH ST"], { kind: "minutes", board: "Zoning Board" }),
    mention("2026-11-05T09:00:00-05:00", ["62 MAIN ST"]),
  ]);
  answer = body(await sendAt("2026-11-07T10:00:00Z"));
  assert.deepEqual([answer.sent, answer.mentions], [2, 2]);
  const byReader = Object.fromEntries(sent.map((m) => [to(m), m]));
  assert.deepEqual(Object.keys(byReader).sort(), ["one@example.org", "two@example.org"]);
  const one = byReader["one@example.org"];
  assert.equal(subject(one), "2 of your alerts came up");
  assert.match(text(one), /62 Main Street\nPlanning Board, agenda for November 7, 2026\n“A site plan at 62 MAIN ST”\nhttps:\/\/salem-ma\.publick\.org\/meetings\/2026-11-05-planning-board\/\?ref=alert-email/);
  assert.match(text(one), /7 High Street\nZoning Board, minutes of November 7, 2026/);
  // No postal address in the footer.
  assert.doesNotMatch(text(one), /PO Box/);
  assert.doesNotMatch(one.Content.Simple.Body.Html.Data, /PO Box/);
  assert.match(text(one), /Not about this address\? https:\/\/salem-ma\.publick\.org\/alerts\/wrong\/\?ref=alert-email/);
  assert.equal(subject(byReader["two@example.org"]), "62 Main Street: Planning Board");
  assert.match(header(one, "List-Unsubscribe"), /^<https:\/\/salem-ma\.publick\.org\/alerts\/unsubscribe\?m=/);
  assert.equal(header(one, "List-Unsubscribe-Post"), "List-Unsubscribe=One-Click");
  assert.ok(text(one).includes("/alerts/manage/?m="));
  // A second publish the same day waits for the next.
  sent = [];
  mentionsJson = MENTIONS([mention("2026-11-07T13:00:00-05:00", ["62 MAIN ST"])]);
  answer = body(await sendAt("2026-11-07T18:00:00Z"));
  assert.equal(answer.skipped, "sent today");
  answer = body(await sendAt("2026-11-08T10:00:00Z"));
  assert.equal(answer.sent, 2);
  // Each delivery is kept for 30 days, by DynamoDB's TTL, and so is the newest mention each reader has been sent.
  const delivery = db.items("deliveries").find((d) => d.delivery === "alert#salem-ma#2026-11-08");
  assert.equal(delivery.expires_at, epoch(now) + 30 * 86_400);
  const through = db.items("deliveries").find((d) => d.email === "one@example.org" && d.delivery === "alert#salem-ma");
  assert.deepEqual(through, { email: "one@example.org", delivery: "alert#salem-ma", through: "2026-11-07T18:00:00.000Z",
                              expires_at: epoch(now) + 30 * 86_400 });
  assert.equal(db.items("sends").find((s) => s.town === "salem-ma").through, "2026-11-07T18:00:00.000Z");
  // A town's readers are read by the index, never by going through the table.
  assert.ok(db.calls.some(([op, input]) => op === "query" && input.IndexName === "by_follow"));
});

test("an email SES doesn't take is tried on the next publish, and one it took isn't sent twice", async () => {
  await followAndConfirm("one@example.org");
  await followAndConfirm("two@example.org");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  sent = [];
  refuse = (input) => (to(input) === "two@example.org" ? sesError("TooManyRequestsException", 429) : null);
  const first = await sendAt("2026-11-07T10:00:00Z");
  assert.equal(first.statusCode, 502);
  sent = [];
  refuse = () => null;
  const again = body(await sendAt("2026-11-07T11:00:00Z"));
  assert.deepEqual(sent.map(to), ["two@example.org"]);
  assert.equal(again.sent, 1);
});

test("a send that failed for some goes on from where each reader got to: only what they haven't had", async () => {
  await followAndConfirm("one@example.org");
  await followAndConfirm("two@example.org");
  await followAndConfirm("three@example.org", "7", "HIGH ST");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  sent = [];
  refuse = (input) => (to(input) === "two@example.org" ? sesError("TooManyRequestsException", 429) : null);
  assert.equal((await sendAt("2026-11-07T10:00:00Z")).statusCode, 502);
  assert.deepEqual(sent.map(to).sort(), ["one@example.org", "two@example.org"]);
  // The next day's send starts from the town's old `through`, with a new mention on each street.
  mentionsJson = MENTIONS([
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"]),
    mention("2026-11-08T04:00:00-05:00", ["62 MAIN ST"], { line: "A variance at 62 MAIN ST" }),
    mention("2026-11-08T05:00:00-05:00", ["7 HIGH ST"]),
  ]);
  sent = [];
  refuse = () => null;
  const answer = body(await sendAt("2026-11-08T10:00:00Z"));
  assert.deepEqual([answer.ok, answer.sent], [true, 3]);
  const byReader = Object.fromEntries(sent.map((m) => [to(m), text(m)]));
  // One had the first mention: only the new one.
  assert.match(byReader["one@example.org"], /A variance at 62 MAIN ST/);
  assert.doesNotMatch(byReader["one@example.org"], /A site plan at 62 MAIN ST/);
  // Two's email failed: both.
  assert.match(byReader["two@example.org"], /A variance at 62 MAIN ST/);
  assert.match(byReader["two@example.org"], /A site plan at 62 MAIN ST/);
  assert.match(byReader["three@example.org"], /A site plan at 7 HIGH ST/);
  assert.equal(db.items("sends").find((s) => s.town === "salem-ma").through, "2026-11-08T10:00:00.000Z");
});

test("a send the Lambda didn't finish goes on from where each reader got to", async () => {
  await followAndConfirm("one@example.org");
  await followAndConfirm("two@example.org");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  sent = [];
  // The Lambda runs out of time once SES has taken one's email, and before it has answered for two's.
  handler = makeForms({
    env, store, now: () => now, log: (message) => logged.push(message), getObject: async (key) => (key === "blobs/mentions" ? mentionsJson : objects[key] ?? null),
    sendEmail: async (input) => {
      sent.push(input);
      if (to(input) === "two@example.org") await new Promise(() => {});
      return { MessageId: "m" };
    },
  });
  now = new Date("2026-11-07T10:00:00Z");
  handler(event("/alerts/send", { headers: { authorization: `Bearer ${HOOK}`, origin: undefined, "content-type": undefined } }));
  for (let i = 0; i < 100; i++) await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(sent.map(to).sort(), ["one@example.org", "two@example.org"]);
  mentionsJson = MENTIONS([
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"]),
    mention("2026-11-08T04:00:00-05:00", ["62 MAIN ST"], { line: "A variance at 62 MAIN ST" }),
  ]);
  sent = [];
  handler = lambda();
  assert.equal(body(await sendAt("2026-11-08T10:00:00Z")).sent, 2);
  const byReader = Object.fromEntries(sent.map((m) => [to(m), text(m)]));
  assert.doesNotMatch(byReader["one@example.org"], /A site plan at 62 MAIN ST/);
  assert.match(byReader["one@example.org"], /A variance at 62 MAIN ST/);
  // SES may or may not have taken two's: it's sent again rather than not at all.
  assert.match(byReader["two@example.org"], /A site plan at 62 MAIN ST/);
  assert.match(byReader["two@example.org"], /A variance at 62 MAIN ST/);
});

test("a reader a send recorded but didn't send to before it ran out of time is sent it the next day", async () => {
  await followAndConfirm("one@example.org");
  await followAndConfirm("two@example.org");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  sent = [];
  // SES never answers for two's email: the Lambda runs out of time with two recorded for the day, and not sent.
  handler = makeForms({
    env, store, now: () => now, log: (message) => logged.push(message),
    getObject: async (key) => (key === "blobs/mentions" ? mentionsJson : objects[key] ?? null),
    sendEmail: async (input) => {
      if (to(input) === "two@example.org") await new Promise(() => {});
      sent.push(input);
      return { MessageId: "m" };
    },
  });
  now = new Date("2026-11-07T10:00:00Z");
  handler(event("/alerts/send", { headers: { authorization: `Bearer ${HOOK}`, origin: undefined, "content-type": undefined } }));
  for (let i = 0; i < 100; i++) await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(sent.map(to), ["one@example.org"]);
  // A publish later that day: two is recorded for the day, so isn't sent, and the town's `through` stays.
  handler = lambda();
  sent = [];
  const again = body(await sendAt("2026-11-07T15:00:00Z"));
  assert.deepEqual([again.ok, again.sent, again.held], [true, 0, 1]);
  assert.equal(db.items("sends").find((s) => s.town === "salem-ma").through, "2026-11-06T10:00:00.000Z");
  // The next day two has it, and one isn't sent it again.
  mentionsJson = MENTIONS([
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"]),
    mention("2026-11-08T04:00:00-05:00", ["62 MAIN ST"], { line: "A variance at 62 MAIN ST" }),
  ]);
  sent = [];
  const next = body(await sendAt("2026-11-08T10:00:00Z"));
  assert.deepEqual([next.ok, next.sent, next.held], [true, 2, undefined]);
  const byReader = Object.fromEntries(sent.map((m) => [to(m), text(m)]));
  assert.doesNotMatch(byReader["one@example.org"], /A site plan at 62 MAIN ST/);
  assert.match(byReader["two@example.org"], /A site plan at 62 MAIN ST/);
  assert.match(byReader["two@example.org"], /A variance at 62 MAIN ST/);
  assert.equal(db.items("sends").find((s) => s.town === "salem-ma").through, "2026-11-08T09:00:00.000Z");
});

test("a reader whose state is from before claims were kept gets what's after the town's last send", async () => {
  await followAndConfirm("one@example.org");
  await followAndConfirm("two@example.org");
  await followAndConfirm("three@example.org");
  sent = [];
  // As sends left it before claims were kept: the town's through and day, and one a day each address was sent.
  await db.put({ TableName: "sends", Item: { town: "salem-ma", through: "2026-11-06T09:00:00.000Z", day: "2026-11-06" } });
  await db.put({ TableName: "deliveries", Item: { email: "one@example.org", delivery: "alert#salem-ma#2026-11-06",
                                                    expires_at: epoch(new Date("2026-12-06T10:00:00Z")) } });
  // Three was sent today's alert by a send that then failed for others.
  await db.put({ TableName: "deliveries", Item: { email: "three@example.org", delivery: "alert#salem-ma#2026-11-07",
                                                    expires_at: epoch(new Date("2026-12-07T09:00:00Z")) } });
  mentionsJson = MENTIONS([
    mention("2026-11-05T04:00:00-05:00", ["62 MAIN ST"], { line: "An old plan at 62 MAIN ST" }),
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"]),
  ]);
  const answer = body(await sendAt("2026-11-07T10:00:00Z"));
  assert.deepEqual([answer.ok, answer.sent], [true, 2]);
  assert.deepEqual(sent.map(to).sort(), ["one@example.org", "two@example.org"]);
  for (const message of sent) {
    assert.match(text(message), /A site plan at 62 MAIN ST/);
    assert.doesNotMatch(text(message), /An old plan/);
  }
});

test("a reader SES won't send to is removed, not tried again", async () => {
  await followAndConfirm("gone@example.org");
  await followAndConfirm("here@example.org");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  refuse = (input) => (to(input) === "gone@example.org" ? sesError("BadRequestException", 400, "The address is on the account-level suppression list") : null);
  const answer = body(await sendAt("2026-11-07T10:00:00Z"));
  assert.deepEqual([answer.ok, answer.sent, answer.removed], [true, 1, 1]);
  assert.deepEqual([...new Set(follows().map((f) => f.email))], ["here@example.org"]);
  assert.deepEqual(db.items("readers").map((r) => r.email), ["here@example.org"]);
  assert.deepEqual([...new Set(db.items("deliveries").map((d) => d.email))], ["here@example.org"]);
  // A follow for an address SES won't send to isn't kept.
  now = new Date("2026-11-08T10:00:00Z");
  refuse = () => sesError("BadRequestException", 400, "The address is on the account-level suppression list");
  const again = await followForm({ email: "gone@example.org" });
  assert.equal(location(again), `${ORIGIN}/alerts/problem/`);
  assert.equal(follows().filter((f) => f.email === "gone@example.org").length, 0);
});

test("a reader's links are the same in every email, list their follows, and remove them", async () => {
  await followAndConfirm("one@example.org", "62");
  await followAndConfirm("one@example.org", "7", "HIGH ST");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  await sendAt("2026-11-07T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-08T04:00:00-05:00", ["7 HIGH ST"])]);
  await sendAt("2026-11-08T10:00:00Z");
  const links = sent.filter((m) => header(m, "List-Unsubscribe")).map((m) => header(m, "List-Unsubscribe"));
  assert.equal(links.length, 2);
  assert.equal(links[0], links[1]);
  // The same token as the Worker made, so the links in its emails keep working.
  const first = readerToken("token-secret", "one@example.org");
  assert.equal(links[0], `<${ORIGIN}/alerts/unsubscribe?m=${first}>`);
  let page = body(await post("/alerts/manage", { m: first }));
  assert.deepEqual(page.follows, [{ town: "salem-ma", key: "62 MAIN ST", name: "62 Main St" }, { town: "salem-ma", key: "7 HIGH ST", name: "7 High St" }]);
  page = body(await post("/alerts/manage", { m: first, remove: "salem-ma|7 HIGH ST" }));
  assert.deepEqual(page.follows, [{ town: "salem-ma", key: "62 MAIN ST", name: "62 Main St" }]);
  assert.equal((await post("/alerts/manage", { m: "wrong" })).statusCode, 404);
  // One-click unsubscribe: a mail app's post, with no Origin, removes everything about the reader.
  const oneClick = await handler(event("/alerts/unsubscribe", { query: `m=${first}`, body: "List-Unsubscribe=One-Click", headers: { origin: undefined } }));
  assert.equal(oneClick.statusCode, 200);
  assert.deepEqual(follows(), []);
  assert.deepEqual(db.items("readers"), []);
  assert.deepEqual(db.items("deliveries"), []);
});

test("removing a reader's last follow drops their token", async () => {
  await followAndConfirm("one@example.org", "62");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  await sendAt("2026-11-07T10:00:00Z");
  const token = readerToken("token-secret", "one@example.org");
  const page = body(await post("/alerts/manage", { m: token, remove: "salem-ma|62 MAIN ST" }));
  assert.deepEqual(page.follows, []);
  assert.deepEqual(db.items("readers"), []);
});

test("an unconfirmed follow expires after UNCONFIRMED_DAYS, whenever DynamoDB deletes it", async () => {
  now = new Date("2026-11-01T10:00:00Z");
  await followForm();
  const token = linkToken(sent[0], "confirm");
  const [row] = follows();
  assert.equal(row.expires_at, epoch(now) + UNCONFIRMED_DAYS * 86_400);
  // Past its days, but not yet deleted: it confirms nothing, and doesn't count.
  now = new Date(Date.parse("2026-11-01T10:00:00Z") + (UNCONFIRMED_DAYS + 1) * 86_400_000);
  assert.equal((await post("/alerts/confirm", { t: token })).statusCode, 404);
  assert.equal(follows()[0].confirmed_at, undefined);
  // Asked for again, it's a new request with a new token.
  await followForm();
  assert.equal(sent.length, 2);
  assert.equal(follows()[0].token, sha256(linkToken(sent[1], "confirm")));
});

test("each email is from its site, at the town's own address when the setting is a domain", async () => {
  env.ALERTS_FROM = "@alerts.example.org";
  await followForm();
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick" <salem-ma@alerts.example.org>');
  env.DIGEST_FROM = "@digest.example.org";
  await post("/digest/subscribe", { email: "reader@example.org" });
  assert.equal(sent[1].FromEmailAddress, '"Salem Publick" <salem-ma@digest.example.org>');
});

test("a town whose name another town in the bucket has is named with its state", async () => {
  hosts = [HOST, "salem-nh.publick.org"];
  handler = lambda();
  env.ALERTS_FROM = "@alerts.example.org";
  env.DIGEST_FROM = "@digest.example.org";
  await followForm();
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick (MA)" <salem-ma@alerts.example.org>');
  await post("/digest/subscribe", { email: "reader@example.org" });
  assert.equal(sent[1].FromEmailAddress, '"Salem Publick (MA)" <salem-ma@digest.example.org>');
  // The alerts' send too.
  await followAndConfirm("send@example.org");
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  sent = [];
  await sendAt("2026-11-07T10:00:00Z");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick (MA)" <salem-ma@alerts.example.org>');
});

test("a failed read of the bucket's sites leaves the name without its state, and the email goes", async () => {
  handler = makeForms({
    env: { ...env, ALERTS_FROM: "@alerts.example.org" }, store, now: () => now, log: (message) => logged.push(message),
    getObject: async (key) => (key === "blobs/mentions" ? mentionsJson : objects[key] ?? null),
    listHosts: async () => { throw new Error("AccessDenied"); },
    sendEmail: async (input) => { sent.push(input); return { MessageId: "m" }; },
  });
  await followForm();
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick" <salem-ma@alerts.example.org>');
  assert.ok(logged.some((m) => m.startsWith("Reading the sites' hostnames")));
});

test("a follow without a house number is the whole street's, exactly that street", async () => {
  await followForm({ email: "street@example.org", number: "" });
  const [row] = follows();
  assert.deepEqual([row.kind, row.key], ["street", "MAIN ST"]);
  assert.equal(subject(sent[0]), "Confirm your alerts for Main St");
  const confirmed = body(await post("/alerts/confirm", { t: linkToken(sent[0], "confirm") }));
  assert.equal(confirmed.name, "Main St");
  // Following both the street and an address on it: each line once.
  await followAndConfirm("both@example.org", "62");
  await followForm({ email: "both@example.org", number: "" });
  await post("/alerts/confirm", { t: linkToken(sent.at(-1), "confirm") });
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([
    mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"]),
    mention("2026-11-07T04:00:00-05:00", ["5 NORTH MAIN ST"], { board: "Zoning Board" }),
    { ...mention("2026-11-07T04:00:00-05:00", []), addresses: [], names: [], streets: ["MAIN ST"], board: "City Council",
      line: "Paving Main Street", address: "Main Street" },
  ]);
  sent = [];
  await sendAt("2026-11-07T10:00:00Z");
  const byReader = Object.fromEntries(sent.map((m) => [to(m), m]));
  const street = text(byReader["street@example.org"]);
  assert.match(street, /62 Main Street\nPlanning Board/);
  assert.match(street, /Main St\nCity Council/);
  // North Main Street isn't Main Street.
  assert.doesNotMatch(street, /North Main|Zoning Board/);
  const twice = text(byReader["both@example.org"]).match(/A site plan at 62 MAIN ST/g);
  assert.equal(twice.length, 1);
  // The reader's page names each kind.
  const page = body(await post("/alerts/manage", { m: readerToken("token-secret", "both@example.org") }));
  assert.deepEqual(page.follows.map((f) => f.name), ["62 Main St", "Main St"]);
});

test("a site without alerts doesn't take their posts", async () => {
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ format: 1, domain: HOST, files: { "index.html": { blob: "home" } } });
  const answer = await followForm();
  assert.equal(answer.statusCode, 405);
  assert.equal((await post("/digest/subscribe", { email: "reader@example.org" })).statusCode, 405);
  assert.equal(follows().length, 0);
  // A site built before the digest's confirm page: its confirmation link would be a 404, so it takes no signup.
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ format: 1, domain: HOST, files: { "digest/thanks/index.html": { blob: "digest-thanks" } } });
  handler = lambda();
  assert.equal((await post("/digest/subscribe", { email: "reader@example.org" })).statusCode, 405);
  assert.equal(subscribers().length, 0);
  // Nor does a hostname with no site.
  delete objects[`sites/${HOST}/current.json`];
  handler = lambda();
  assert.equal((await followForm()).statusCode, 405);
});

test("mentions.json is read from where the build's files are", async () => {
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ ...manifest(), blobs: `sites/${HOST}/blobs/` });
  objects[`sites/${HOST}/blobs/mentions`] = MENTIONS([]).replace("Salem Publick", "Salem's Own");
  await followForm();
  assert.equal(sent[0].FromEmailAddress, `"Salem's Own" <alerts@alerts.example.org>`);
});

// ---- Who may ask -------------------------------------------------------------------

test("only CloudFront, with the origin secret, is answered", async () => {
  for (const secret of [undefined, "", "wrong", `${SECRET}x`]) {
    const answer = await handler(event("/alerts/follow", { body: "email=a%40b.org&street=MAIN+ST", headers: { "x-publick-origin-secret": secret } }));
    assert.equal(answer.statusCode, 403, String(secret));
  }
  // With no secret set, nothing is.
  delete env.ORIGIN_SECRET;
  assert.equal((await followForm()).statusCode, 403);
  assert.equal(sent.length, 0);
  assert.equal(follows().length, 0);
});

test("only a site's own hostname, one name under SITES_DOMAIN, is answered", async () => {
  for (const host of [undefined, "", "publick.org", "evil.example", "salem-ma.publick.org.evil.example", "a.salem-ma.publick.org",
    "-x.publick.org", "salem_ma.publick.org", "salem-ma.publick.org:443"]) {
    const answer = await post("/alerts/follow", { email: "reader@example.org", street: "MAIN ST" }, { "x-publick-host": host });
    assert.equal(answer.statusCode, 403, String(host));
  }
  delete env.SITES_DOMAIN;
  assert.equal((await followForm()).statusCode, 403);
  env.SITES_DOMAIN = "publick.org";
  // In any case, as the viewer function gives it in lower case.
  assert.equal(location(await post("/alerts/follow", { email: "reader@example.org", street: "MAIN ST" }, { "x-publick-host": "Salem-MA.publick.org" })),
    `${ORIGIN}/alerts/thanks/`);
  assert.equal(sent.length, 1);
});

test("only a POST to a form's path is taken", async () => {
  const get = await handler(event("/alerts/follow", { method: "GET" }));
  assert.equal(get.statusCode, 405);
  assert.equal(get.headers.Allow, "POST");
  assert.equal((await handler(event("/digest/"))).statusCode, 404);
  assert.equal((await handler(event("/constructor"))).statusCode, 404);
});

test("a body CloudFront gives in base64 is read as any other", async () => {
  const answer = await handler(event("/alerts/follow", { body: "email=reader%40example.org&number=62&street=MAIN+ST", base64: true }));
  assert.equal(location(answer), `${ORIGIN}/alerts/thanks/`);
  assert.equal(follows()[0].key, "62 MAIN ST");
});

test("a bucket or store that fails is a plain 503, and the logs keep no address or token", async () => {
  const failing = makeForms({
    env, store, now: () => now, log: (message) => logged.push(message), sendEmail: async () => ({}),
    getObject: async () => { throw new Error("S3 is down for reader@example.org"); },
  });
  const answer = await failing(event("/alerts/follow", { body: "email=reader%40example.org&street=MAIN+ST" }));
  assert.equal(answer.statusCode, 503);
  assert.equal(answer.headers["Retry-After"], "60");
  assert.ok(logged.length && logged.every((m) => m.startsWith("FAILED ")), logged.join("\n"));
  assert.ok(!logged.some((m) => m.includes("reader@example.org")), logged.join("\n"));
});

// ---- The digest ------------------------------------------------------------------

const signUp = (fields = { email: "Reader@Example.org" }, headers = {}) => post("/digest/subscribe", fields, headers);
const subscribers = () => db.items("subscribers");

test("a new address is kept unconfirmed on its town's list, and asked to confirm", async () => {
  const answer = await signUp();
  assert.equal(answer.statusCode, 303);
  assert.equal(location(answer), `${ORIGIN}/digest/thanks/`);
  const [row] = subscribers();
  assert.deepEqual([row.list, row.email, row.state, row.confirmed_at], ["salem-ma-en", "reader@example.org", "unconfirmed", undefined]);
  assert.equal(row.expires_at, epoch(now) + UNCONFIRMED_DAYS * 86_400);
  assert.equal(sent.length, 1);
  assert.equal(to(sent[0]), "reader@example.org");
  // From the site's name, from the digest's feed, at DIGEST_FROM.
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick" <digest@digest.example.org>');
  assert.equal(subject(sent[0]), "Confirm your Salem Publick weekly digest");
  // A link to the confirmation page, whose button posts the token; stored only as its hash.
  assert.equal(linkAt(sent[0]), `${ORIGIN}/digest/confirm/`);
  assert.match(text(sent[0]), /\/digest\/confirm\/\?t=[A-Za-z0-9_-]+\n/);
  assert.match(text(sent[0]), /^Confirm your email to get the Salem Publick weekly digest every Sunday/);
  assert.match(text(sent[0]), /Didn't sign up\? Ignore this email and you won't get anything from us\.$/);
  const token = linkToken(sent[0], "digest/confirm");
  assert.equal(row.token, sha256(token));
  assert.ok(!JSON.stringify(subscribers()).includes(token));
  // No one-click unsubscribe on a confirmation.
  assert.equal(header(sent[0], "List-Unsubscribe"), undefined);
});

test("an address already confirmed, or suppressed, is sent nothing, and answered the same way", async () => {
  await signUp();
  await post("/digest/confirm", { t: linkToken(sent[0], "digest/confirm") });
  const answer = await signUp();
  assert.equal(location(answer), `${ORIGIN}/digest/thanks/`);
  assert.equal(sent.length, 1);
  assert.equal(subscribers()[0].state, "confirmed");
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "gone@example.org", state: "suppressed" } });
  assert.equal(location(await signUp({ email: "gone@example.org" })), `${ORIGIN}/digest/thanks/`);
  assert.equal(sent.length, 1);
  assert.equal(subscribers().find((s) => s.email === "gone@example.org").state, "suppressed");
});

test("an address that unsubscribed, or never confirmed, is asked to confirm again", async () => {
  await signUp();
  const first = linkToken(sent[0], "digest/confirm");
  // Never confirmed: a new token, and the old one confirms nothing.
  await signUp();
  assert.equal(sent.length, 2);
  const second = linkToken(sent[1], "digest/confirm");
  assert.notEqual(first, second);
  assert.equal((await post("/digest/confirm", { t: first })).statusCode, 404);
  assert.equal(body(await post("/digest/confirm", { t: second })).ok, true);
  // Unsubscribed, then signed up again.
  const unsubscribe = digestToken("digest-secret", "salem-ma-en", "reader@example.org");
  await handler(event("/digest/unsubscribe", { query: `m=${unsubscribe}&l=salem-ma-en`, body: "List-Unsubscribe=One-Click", headers: { origin: undefined } }));
  assert.deepEqual(subscribers(), []);
  now = new Date("2026-11-06T12:00:00Z");
  await signUp();
  assert.equal(sent.length, 3);
  const [row] = subscribers();
  assert.equal(row.state, "unconfirmed");
  assert.equal(row.token, sha256(linkToken(sent[2], "digest/confirm")));
  assert.ok(row.expires_at > epoch(now));
});

test("a signup that can't be taken: the 'didn't work' page, the hidden field, and another site's page", async () => {
  // The hidden field bots fill in: answered as if done, and nothing sent.
  assert.equal(location(await signUp({ email: "bot@example.org", website: "https://spam.example" })), `${ORIGIN}/digest/thanks/`);
  for (const email of ["", "not an address", `${"a".repeat(250)}@example.org`]) {
    assert.equal(location(await signUp({ email })), `${ORIGIN}/digest/problem/`, email);
  }
  // Too long, said or sent, or not URL-encoded.
  assert.equal(location(await signUp({ email: "reader@example.org" }, { "content-length": String(MAX_FORM_BYTES + 1) })), `${ORIGIN}/digest/problem/`);
  assert.equal(location(await signUp({ email: "reader@example.org", x: "a".repeat(MAX_FORM_BYTES) })), `${ORIGIN}/digest/problem/`);
  assert.equal(location(await signUp({ email: "reader@example.org" }, { "content-type": "multipart/form-data; boundary=x" })), `${ORIGIN}/digest/problem/`);
  // Only the town's own pages post here.
  for (const origin of ["https://evil.example", "https://u.publick.org", "null", undefined]) {
    assert.equal((await signUp({ email: "reader@example.org" }, { origin })).statusCode, 403, String(origin));
  }
  // Without its settings.
  delete env.DIGEST_FROM;
  assert.equal(location(await signUp()), `${ORIGIN}/digest/problem/`);
  assert.equal(sent.length, 0);
  assert.deepEqual(subscribers(), []);
});

test("an address SES won't send to isn't kept, and one it can't take now is tried again on the next signup", async () => {
  refuse = () => sesError("BadRequestException", 400, "The address is on the account-level suppression list");
  assert.equal(location(await signUp()), `${ORIGIN}/digest/problem/`);
  assert.deepEqual(subscribers(), []);
  refuse = () => sesError("TooManyRequestsException", 429);
  assert.equal(location(await signUp()), `${ORIGIN}/digest/problem/`);
  refuse = () => null;
  assert.equal(location(await signUp()), `${ORIGIN}/digest/thanks/`);
  assert.equal(sent.length, 3);
  assert.ok(!logged.some((m) => m.toLowerCase().includes("reader@")), logged.join("\n"));
  assert.ok(logged.some((m) => m.startsWith("FAILED ") && m.includes("TooManyRequestsException (HTTP 429)")), logged.join("\n"));
});

test("an address gets at most CONFIRMS_PER_DAY confirmation emails a day, the digest's and the alerts' together", async () => {
  for (let n = 0; n < CONFIRMS_PER_DAY + 2; n++) assert.equal(location(await signUp()), `${ORIGIN}/digest/thanks/`);
  assert.equal(sent.length, CONFIRMS_PER_DAY);
  assert.equal(location(await followForm()), `${ORIGIN}/alerts/thanks/`);
  assert.equal(sent.length, CONFIRMS_PER_DAY);
  // Another address isn't held back.
  await signUp({ email: "other@example.org" });
  assert.equal(sent.length, CONFIRMS_PER_DAY + 1);
  now = new Date("2026-11-06T09:00:00Z");
  await signUp();
  assert.equal(sent.length, CONFIRMS_PER_DAY + 2);
});

test("a signup from another language's page goes on to that language's answer, on the English list", async () => {
  objects[`sites/${HOST}/current.json`] = JSON.stringify(manifest({ "es/digest/thanks/index.html": { blob: "gracias" } }));
  assert.equal(location(await signUp({ email: "reader@example.org", lang: "es" })), `${ORIGIN}/es/digest/thanks/`);
  assert.equal(subscribers()[0].list, "salem-ma-en");
  assert.equal(linkAt(sent[0]), `${ORIGIN}/es/digest/confirm/`);
  assert.equal(location(await signUp({ email: "not an address", lang: "es" })), `${ORIGIN}/es/digest/problem/`);
  for (const lang of ["en", "fr", "../x", ""]) {
    assert.equal(location(await signUp({ email: "reader@example.org", lang })), `${ORIGIN}/digest/thanks/`, lang);
  }
});

test("confirming a subscription takes the button's post, and answers its list", async () => {
  await signUp();
  const token = linkToken(sent[0], "digest/confirm");
  assert.equal((await post("/digest/confirm", { t: token }, { origin: "https://evil.example" })).statusCode, 400);
  assert.equal((await post("/digest/confirm", {})).statusCode, 400);
  assert.equal((await post("/digest/confirm", { t: "nope" })).statusCode, 404);
  const answer = await post("/digest/confirm", { t: token });
  assert.equal(answer.statusCode, 200);
  assert.deepEqual(body(answer), { ok: true, list: "salem-ma-en" });
  const [row] = subscribers();
  assert.equal(row.state, "confirmed");
  assert.equal(row.confirmed_at, now.toISOString());
  assert.equal(row.expires_at, undefined);
  assert.equal(row.unsubscribe, sha256(digestToken("digest-secret", "salem-ma-en", "reader@example.org")));
  // Again: still confirmed, from when it first was.
  now = new Date("2026-11-05T13:00:00Z");
  assert.deepEqual(body(await post("/digest/confirm", { t: token })), { ok: true, list: "salem-ma-en" });
  assert.equal(subscribers()[0].confirmed_at, "2026-11-05T12:00:00.000Z");
});

test("a subscription not confirmed in UNCONFIRMED_DAYS can't be", async () => {
  await signUp();
  now = new Date(now.getTime() + (UNCONFIRMED_DAYS + 1) * 86_400_000);
  assert.equal((await post("/digest/confirm", { t: linkToken(sent[0], "digest/confirm") })).statusCode, 404);
  assert.equal(subscribers()[0].state, "unconfirmed");
});

test("a digest's one-click unsubscribe, with no Origin, ends that subscription alone and never says if it was there", async () => {
  for (const email of ["reader@example.org", "other@example.org"]) {
    await signUp({ email });
    await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") });
  }
  const token = digestToken("digest-secret", "salem-ma-en", "reader@example.org");
  const oneClick = (query) => handler(event("/digest/unsubscribe", { query, body: "List-Unsubscribe=One-Click", headers: { origin: undefined } }));
  // A wrong token, or another list's: the same answer, and nothing changed.
  for (const query of ["m=wrong&l=salem-ma-en", `m=${token}&l=gloucester-ma-en`]) {
    const answer = await oneClick(query);
    assert.deepEqual([answer.statusCode, answer.body], [200, "Unsubscribed."]);
  }
  assert.deepEqual(subscribers().map((s) => s.state), ["confirmed", "confirmed"]);
  const answer = await oneClick(`m=${token}&l=salem-ma-en`);
  assert.deepEqual([answer.statusCode, answer.body], [200, "Unsubscribed."]);
  assert.deepEqual(subscribers().map((s) => [s.email, s.state]), [["other@example.org", "confirmed"]]);
  // Again, and from the unsubscribe page's form: the same answer.
  assert.equal((await post("/digest/unsubscribe", { m: token, l: "salem-ma-en" })).statusCode, 200);
  assert.equal((await oneClick("")).statusCode, 404);
  // Taken even where the site has no signup now.
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ format: 1, domain: HOST, files: {} });
  handler = lambda();
  const other = digestToken("digest-secret", "salem-ma-en", "other@example.org");
  assert.equal((await oneClick(`m=${other}&l=salem-ma-en`)).statusCode, 200);
  assert.deepEqual(subscribers(), []);
});

test("the digest's sender reads a list's confirmed addresses by pages", async () => {
  for (let n = 0; n < 7; n++) {
    await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: `r${n}@example.org`, state: n === 3 ? "unsubscribed" : "confirmed" } });
  }
  await db.put({ TableName: "subscribers", Item: { list: "gloucester-ma-en", email: "g@example.org", state: "confirmed" } });
  const emails = [];
  let cursor = null;
  do {
    const page = await store.confirmedSubscribers("salem-ma-en", { limit: 3, cursor });
    emails.push(...page.emails);
    cursor = page.cursor;
  } while (cursor);
  assert.deepEqual(emails, ["r0@example.org", "r1@example.org", "r2@example.org", "r4@example.org", "r5@example.org", "r6@example.org"]);
});

// ---- Notices of confirmations -----------------------------------------------------

const NOTIFY = "notices@example.net";
const notices = () => sent.filter((message) => to(message) === NOTIFY);

test("with NOTIFY_TO set, a digest subscription's first confirmation is told there, with the list's count", async () => {
  env.NOTIFY_TO = NOTIFY;
  // Another town's list isn't counted.
  await db.put({ TableName: "subscribers", Item: { list: "gloucester-ma-en", email: "else@example.org", state: "confirmed" } });
  await signUp();
  // Nothing at the form's post: only once the reader confirms.
  assert.equal(notices().length, 0);
  assert.equal(body(await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") })).ok, true);
  assert.equal(notices().length, 1);
  const [notice] = notices();
  assert.equal(subject(notice), "New digest subscriber: reader@example.org, Salem Publick (1 confirmed)");
  assert.match(text(notice), /List: salem-ma-en\nSite: https:\/\/salem-ma\.publick\.org$/);
  assert.equal(notice.FromEmailAddress, '"Publick" <digest@digest.example.org>');
  assert.equal(header(notice, "List-Unsubscribe"), undefined);
  // Confirming again tells nothing more.
  await post("/digest/confirm", { t: linkToken(sent.find((m) => to(m) === "reader@example.org"), "digest/confirm") });
  assert.equal(notices().length, 1);
  // The next address counts both; one still unconfirmed isn't counted.
  await signUp({ email: "waiting@example.org" });
  await signUp({ email: "other@example.org" });
  await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") });
  assert.equal(subject(notices()[1]), "New digest subscriber: other@example.org, Salem Publick (2 confirmed)");
});

test("with NOTIFY_TO set, a follow's first confirmation is told there, with the address followed", async () => {
  env.NOTIFY_TO = NOTIFY;
  mentionsJson = MENTIONS([]);
  await followForm();
  assert.equal(notices().length, 0);
  const token = linkToken(sent.at(-1), "confirm");
  assert.equal((await post("/alerts/confirm", { t: token })).statusCode, 200);
  assert.equal(notices().length, 1);
  assert.equal(subject(notices()[0]), "New alert follower: reader@example.org, Salem Publick, 62 Main St");
  assert.match(text(notices()[0]), /Town: salem-ma\nSite: https:\/\/salem-ma\.publick\.org$/);
  assert.equal(notices()[0].FromEmailAddress, '"Publick" <alerts@alerts.example.org>');
  await post("/alerts/confirm", { t: token });
  assert.equal(notices().length, 1);
});

test("two confirmations at once tell of it once, whatever the index read before them said", async () => {
  env.NOTIFY_TO = NOTIFY;
  await signUp();
  const digestToken_ = linkToken(sent.at(-1), "digest/confirm");
  await followForm();
  const followToken = linkToken(sent.at(-1), "confirm");
  // Both requests read the row as unconfirmed (an index read is eventually consistent) before either updates it.
  const [a, b] = await Promise.all([post("/digest/confirm", { t: digestToken_ }), post("/digest/confirm", { t: digestToken_ })]);
  const [c, d] = await Promise.all([post("/alerts/confirm", { t: followToken }), post("/alerts/confirm", { t: followToken })]);
  assert.deepEqual([a, b, c, d].map((answer) => answer.statusCode), [200, 200, 200, 200]);
  assert.deepEqual(notices().map(subject), [
    "New digest subscriber: reader@example.org, Salem Publick (1 confirmed)",
    "New alert follower: reader@example.org, Salem Publick, 62 Main St",
  ]);
});

test("a list's count is read by pages", async () => {
  for (let i = 0; i < 7; i++) await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: `r${i}@example.org`, state: i % 2 ? "unconfirmed" : "confirmed" } });
  const query = db.query.bind(db);
  db.query = (input) => query({ ...input, Limit: 2 });
  assert.equal(await store.confirmedCount("salem-ma-en"), 4);
  assert.equal(db.calls.filter(([op]) => op === "query").length, 4);
  assert.ok(db.calls.every(([op, input]) => op !== "query" || input.ConsistentRead));
});

test("without NOTIFY_TO, a confirmation tells no one", async () => {
  await signUp();
  await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") });
  await followAndConfirm("reader@example.org");
  assert.deepEqual(sent.map(to), ["reader@example.org", "reader@example.org"]);
  assert.equal(db.calls.filter(([op, input]) => op === "query" && input.Select === "COUNT").length, 0);
});

test("a notice SES won't take, or a count that fails, never fails the confirmation, and the logs keep no address", async () => {
  env.NOTIFY_TO = NOTIFY;
  refuse = (input) => (input.Destination.ToAddresses[0] === NOTIFY ? sesError("TooManyRequestsException", 429, `throttled for ${NOTIFY}`) : null);
  await signUp();
  assert.deepEqual(body(await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") })), { ok: true, list: "salem-ma-en" });
  assert.equal(subscribers()[0].state, "confirmed");
  await followForm();
  assert.equal((await post("/alerts/confirm", { t: linkToken(sent.at(-1), "confirm") })).statusCode, 200);
  assert.ok(follows()[0].confirmed_at);
  assert.deepEqual(logged, [
    "Digest confirmation on salem-ma.publick.org: the notice wasn't sent: TooManyRequestsException (HTTP 429)",
    "Alerts confirmation on salem-ma.publick.org: the notice wasn't sent: TooManyRequestsException (HTTP 429)",
  ]);
  // The store failing to count: the same.
  refuse = () => null;
  logged = [];
  const query = db.query.bind(db);
  db.query = async (input) => {
    if (input.Select === "COUNT") throw sesError("ProvisionedThroughputExceededException", 400);
    return query(input);
  };
  await signUp({ email: "other@example.org" });
  assert.equal(body(await post("/digest/confirm", { t: linkToken(sent.at(-1), "digest/confirm") })).ok, true);
  assert.deepEqual(logged, ["Digest confirmation on salem-ma.publick.org: the notice wasn't sent: ProvisionedThroughputExceededException (HTTP 400)"]);
  assert.ok(!logged.join("\n").includes("@"));
});

test("a digest token is the list's and the address's alone", () => {
  const token = digestToken("s", "salem-ma-en", "reader@example.org");
  assert.equal(token, digestToken("s", "salem-ma-en", "reader@example.org"));
  assert.match(token, /^[A-Za-z0-9_-]{43}$/);
  assert.notEqual(token, digestToken("s", "gloucester-ma-en", "reader@example.org"));
  assert.notEqual(token, digestToken("s", "salem-ma-en", "other@example.org"));
  assert.notEqual(token, digestToken("t", "salem-ma-en", "reader@example.org"));
});

// ---- SES -------------------------------------------------------------------------

test("SES's input: the headers for one-click unsubscribe, the configuration set, and a From outside ASCII", () => {
  const email = { from: '"Española Publick" <espanola@alerts.example.org>', to: "r@example.org", subject: "S", text: "T", html: "<p>H</p>",
                  unsubscribe: "https://espanola-nm.publick.org/alerts/unsubscribe?m=x" };
  const input = sesInput(email, "forms");
  assert.equal(input.FromEmailAddress, `=?UTF-8?B?${Buffer.from("Española Publick").toString("base64")}?= <espanola@alerts.example.org>`);
  assert.deepEqual(input.Destination, { ToAddresses: ["r@example.org"] });
  assert.equal(input.ConfigurationSetName, "forms");
  assert.deepEqual(input.Content.Simple.Headers, [
    { Name: "List-Unsubscribe", Value: "<https://espanola-nm.publick.org/alerts/unsubscribe?m=x>" },
    { Name: "List-Unsubscribe-Post", Value: "List-Unsubscribe=One-Click" },
  ]);
  assert.equal(sesInput({ ...email, from: '"Salem Publick" <a@b.org>' }).FromEmailAddress, '"Salem Publick" <a@b.org>');
  // A recipient SES refuses, as against a try that may go later.
  assert.ok(recipientRefused(sesError("BadRequestException", 400, "The address is on the account-level suppression list")));
  for (const name of ["MessageRejected", "TooManyRequestsException", "LimitExceededException", "SendingPausedException", "InternalFailure"]) {
    assert.ok(!recipientRefused(sesError(name)), name);
  }
});

test("a manifest is read again within a minute of a publish", async () => {
  await followForm();
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ format: 1, domain: HOST, files: {} });
  now = new Date(now.getTime() + 60_000);
  assert.equal((await followForm({ email: "next@example.org" })).statusCode, 405);
});

test("a send reads the manifest as just published, not as kept", async () => {
  assert.notEqual((await followForm()).statusCode, 405);
  objects[`sites/${HOST}/current.json`] = JSON.stringify({ format: 1, domain: HOST, files: {} });
  // Kept for a form, within the minute...
  assert.notEqual((await followForm({ email: "next@example.org" })).statusCode, 405);
  // ...but a send reads it again.
  assert.equal((await hook()).statusCode, 405);
});

// ---- SES's bounce and complaint events (forms-events.mjs) ------------------------------------

const tagsOf = (input) => Object.fromEntries((input.EmailTags || []).map((t) => [t.Name, t.Value]));

// An event as EventBridge gives it, for an email with the given SES tags.
function sesEvent(type, emails, tags, bounceType = "Permanent") {
  const mail = { messageId: "m1", destination: emails, tags: { "ses:configuration-set": ["publick-sites"],
    ...Object.fromEntries(Object.entries(tags).map(([k, v]) => [k, [v]])) } };
  const detail = type === "Bounce"
    ? { eventType: "Bounce", mail, bounce: { bounceType, bouncedRecipients: emails.map((emailAddress) => ({ emailAddress })) } }
    : { eventType: "Complaint", mail, complaint: { complainedRecipients: emails.map((emailAddress) => ({ emailAddress })) } };
  return { source: "aws.ses", "detail-type": type === "Bounce" ? "Email Bounced" : "Email Complaint Received", detail };
}

test("each email says what it is in its SES tags", async () => {
  await signUp();
  await followForm();
  assert.deepEqual(tagsOf(sent[0]), { kind: "digest-confirm", list: "salem-ma-en" });
  assert.deepEqual(tagsOf(sent[1]), { kind: "alerts-confirm", town: "salem-ma" });
  await followAndConfirm("one@example.org", "62");
  sent = [];
  await sendAt("2026-11-06T10:00:00Z");
  mentionsJson = MENTIONS([mention("2026-11-07T04:00:00-05:00", ["62 MAIN ST"])]);
  await sendAt("2026-11-07T10:00:00Z");
  assert.ok(sent.length >= 1);
  for (const input of sent) assert.deepEqual(tagsOf(input), { kind: "alert", town: "salem-ma" });
  assert.deepEqual(tagsOf(sesInput({ from: "a@b.c", to: "d@e.f", subject: "s", text: "t", html: "h", tags: { list: "salem ma.en!" } })), { list: "salemmaen" });
});

test("a bounce for good or a complaint stops a reader's alerts, and deletes them", async () => {
  await followAndConfirm("one@example.org", "62");
  await followAndConfirm("two@example.org", "62");
  const events = makeEvents({ store, log: (m) => logged.push(m) });
  assert.deepEqual(await events(sesEvent("Bounce", ["One@Example.org"], { kind: "alert", town: "salem-ma" }, "Transient")), { done: 0 });
  assert.equal(follows().filter((f) => f.email === "one@example.org").length, 1);
  assert.deepEqual(await events(sesEvent("Bounce", ["One@Example.org"], { kind: "alert", town: "salem-ma" })), { done: 1 });
  assert.deepEqual(follows().map((f) => f.email), ["two@example.org"]);
  assert.deepEqual(await events(sesEvent("Complaint", ["two@example.org"], { kind: "alerts-confirm", town: "salem-ma" })), { done: 1 });
  assert.deepEqual(follows(), []);
  assert.ok(!logged.some((m) => m.toLowerCase().includes("one@") || m.toLowerCase().includes("two@")), logged.join("\n"));
});

test("a bounce for good or a complaint marks a digest address suppressed on its list, and its signup sends nothing", async () => {
  await signUp();
  const events = makeEvents({ store, log: (m) => logged.push(m) });
  assert.deepEqual(await events(sesEvent("Bounce", ["reader@example.org"], { kind: "digest-confirm", list: "salem-ma-en" })), { done: 1 });
  const [row] = subscribers();
  assert.deepEqual([row.state, row.token, row.expires_at], ["suppressed", undefined, undefined]);
  sent = [];
  await signUp();
  assert.equal(sent.length, 0);
  assert.equal(subscribers()[0].state, "suppressed");
  // A complaint about an issue, from a confirmed address; and one from an address no longer on the list.
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "other@example.org", state: "confirmed", unsubscribe: "u" } });
  await events(sesEvent("Complaint", ["other@example.org", "gone@example.org"], { kind: "digest", list: "salem-ma-en" }));
  const byEmail = Object.fromEntries(subscribers().map((r) => [r.email, r]));
  assert.deepEqual([byEmail["other@example.org"].state, byEmail["other@example.org"].unsubscribe], ["suppressed", undefined]);
  assert.equal(byEmail["gone@example.org"].state, "suppressed");
  assert.deepEqual((await store.confirmedSubscribers("salem-ma-en")).emails, []);
});

test("an SES event that isn't the forms' is logged and left, and a failure is tried again", async () => {
  const events = makeEvents({ store, log: (m) => logged.push(m) });
  assert.deepEqual(await events(sesEvent("Complaint", ["x@example.org"], {})), { done: 0 });
  assert.deepEqual(await events(sesEvent("Complaint", ["x@example.org"], { kind: "digest", list: "../other" })), { done: 0 });
  assert.deepEqual(await events(sesEvent("Complaint", ["x@example.org"], { kind: "digest", list: "lowell-ma-pt-br" })), { done: 1 });
  assert.equal(readEvent({ source: "aws.ses", detail: { eventType: "Delivery", mail: {} } }), null);
  assert.ok(logged.some((m) => m.includes("without the forms' tags")), logged.join("\n"));
  const failing = makeEvents({ store: { forget: async () => { throw Object.assign(new Error("down"), { name: "ProvisionedThroughputExceededException" }); } },
                               log: (m) => logged.push(m) });
  await assert.rejects(failing(sesEvent("Complaint", ["x@example.org"], { kind: "alert", town: "salem-ma" })));
  assert.ok(logged.some((m) => m.startsWith("FAILED SES Complaint")), logged.join("\n"));
});

// ---- The digest's sender (digest-sender.mjs) -----------------------------------------------

// A town's /digest/feed.xml, as pipeline/build_site.py write_digest_feed writes it (worker/scheduler.test.js).
function digestFeed(title, link, pubDate, body) {
  const esc = (t) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n'
    + `<title>Salem Publick: Weekly digest</title><link>${ORIGIN}/digest/</link><description>Each week</description>\n`
    + `<item><title>${esc(title)}</title><link>${link}</link><guid isPermaLink="true">${link}</guid>`
    + `<pubDate>${pubDate}</pubDate><description>${esc(body)}</description></item>\n`
    + `<item><title>Week of November 30, 2026</title><link>${ORIGIN}/digest/2026-11-30/</link><guid isPermaLink="true">x</guid>`
    + "<pubDate>Sun, 29 Nov 2026 07:00:00 -0500</pubDate><description>old</description></item>\n</channel></rss>\n";
}

const ISSUE_BODY = '<p>Meetings & minutes</p><p><a href="{{ unsubscribe_url }}">Unsubscribe</a></p>';
// Due Sunday, December 6, at 7 AM in Salem: 12:00 UTC.
const DUE = new Date("2026-12-06T12:00:00Z");
let queued, digestSender, infos;

function sender(extra = {}) {
  return makeDigestSender({
    env: { ...env, DIGEST_SEND: "on", SES_CONFIGURATION_SET: "publick-sites", ...extra },
    store, now: () => now, log: (message) => logged.push(message), info: (message) => infos.push(message), sleep: async () => {},
    getObject: async (key) => objects[key] ?? null,
    listHosts: async () => ["salem-ma.publick.org", "Gloucester-MA.publick.org", "preview.salem-ma.publick.org", "other.example.org",
      ...hosts.slice(2)],
    sendEmail: async (input) => {
      sent.push(input);
      const error = refuse(input);
      if (error) throw error;
      return { MessageId: `m${sent.length}` };
    },
    enqueue: async (bodies) => { queued.push(...structuredClone(bodies)); },
  });
}

async function subscribe(...emails) {
  for (const email of emails) {
    await db.put({ TableName: "subscribers", Item: {
      list: "salem-ma-en", email, state: "confirmed", unsubscribe: sha256(digestToken("digest-secret", "salem-ma-en", email)),
    } });
  }
}

const html = (message) => message.Content.Simple.Body.Html.Data;
const run = (at = new Date(now.getTime() - 60_000)) => ({ host: HOST, at: at.toISOString() });

// Each digest test's start: the issue in the feed, and the clock 35 minutes past its time.
function digestSetUp() {
  objects["blobs/feed"] = digestFeed("Week of December 7, 2026", `${ORIGIN}/digest/2026-12-07/`, "Sun, 06 Dec 2026 07:00:00 -0500", ISSUE_BODY);
  now = new Date(DUE.getTime() + 35 * 60_000);
  queued = [];
  infos = [];
  digestSender = sender();
}

test("the digest's run puts a message on the queue for each site, ten to a request, and reads no town's files", async () => {
  digestSetUp();
  const many = Array.from({ length: 23 }, (_, n) => `town-${n}.publick.org`);
  const batches = [];
  const planner = makeDigestSender({
    env: { ...env, DIGEST_SEND: "on" }, store, log: (m) => logged.push(m), info: (m) => infos.push(m),
    getObject: async () => { throw new Error("no reads"); },
    listHosts: async () => [...many, "preview.salem-ma.publick.org", "publick.org", "other.example.org"],
    sendEmail: async () => { throw new Error("no sends"); },
    enqueue: async (bodies) => {
      if (bodies.some((b) => b.host === "town-12.publick.org")) throw new Error("SQS refused");
      batches.push(bodies);
    },
  });
  const result = await planner.plan(now);
  assert.deepEqual(result, { queued: 13, failed: 10 });
  assert.ok(batches.every((b) => b.length <= 10));
  assert.deepEqual(batches.flat().map((b) => b.at), Array(13).fill(now.toISOString()));
  assert.ok(logged.some((m) => m.startsWith("FAILED Digest: town-10.publick.org")));
});

test("the digest is from the town's own address, its name with its state when another town has the name", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  hosts = [HOST, "gloucester-ma.publick.org", "salem-nh.publick.org"];
  digestSender = sender({ DIGEST_FROM: "@digest.example.org" });
  assert.equal((await digestSender.sendTown(run())).done, "sent");
  assert.equal(sent[0].FromEmailAddress, '"Salem Publick (MA)" <salem-ma@digest.example.org>');
});

test("the digest's sender sends a town's issue to its confirmed addresses, once, each with its own unsubscribe", async () => {
  digestSetUp();
  await subscribe("a@example.org", "b@example.org");
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "u@example.org", state: "unconfirmed" } });
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "s@example.org", state: "suppressed" } });
  const result = await digestSender.sendTown(run());
  assert.equal(result.done, "sent");
  assert.equal(result.count, 2);
  assert.deepEqual(sent.map(to), ["a@example.org", "b@example.org"]);
  const [first] = sent;
  assert.equal(subject(first), "Salem Publick: Week of December 7, 2026");
  assert.equal(first.FromEmailAddress, '"Salem Publick" <digest@digest.example.org>');
  assert.equal(first.ConfigurationSetName, "publick-sites");
  assert.deepEqual(first.EmailTags, [{ Name: "kind", Value: "digest" }, { Name: "list", Value: "salem-ma-en" }]);
  const token = digestToken("digest-secret", "salem-ma-en", "a@example.org");
  assert.ok(html(first).includes(`href="${ORIGIN}/digest/unsubscribe/?m=${token}&amp;l=salem-ma-en"`));
  assert.ok(!html(first).includes("{{"));
  assert.ok(text(first).includes(`Unsubscribe: ${ORIGIN}/digest/unsubscribe/?m=${token}&l=salem-ma-en`));
  assert.equal(header(first, "List-Unsubscribe"), `<${ORIGIN}/digest/unsubscribe?m=${token}&l=salem-ma-en>`);
  // Its one-click unsubscribe ends that subscription.
  const oneClick = await handler(event("/digest/unsubscribe", { query: `m=${token}&l=salem-ma-en`, headers: { origin: undefined } }));
  assert.equal(oneClick.statusCode, 200);
  assert.equal(await store.subscriber("salem-ma-en", "a@example.org"), null);
  // The next run, within the window, sends nothing again.
  sent = [];
  now = new Date(now.getTime() + 3600_000);
  assert.equal((await digestSender.sendTown(run())).done, "already_sent");
  assert.equal(sent.length, 0);
  const record = await store.digestSend("salem-ma-en");
  assert.deepEqual([record.week, record.state, record.count], ["2026-12-07", "sent", 2]);
  assert.ok(db.items("deliveries").some((d) => d.delivery === "digest#salem-ma-en#2026-12-07" && d.email === "b@example.org"));
});

test("the digest's sender sends nothing before an issue's time, or after its window", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  now = new Date(DUE.getTime() - 25 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "not_due");
  now = new Date(DUE.getTime() + 7 * 3600_000 + 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "not_due");
  assert.equal(sent.length, 0);
  assert.ok(!logged.some((m) => m.startsWith("FAILED")));
});

test("with DIGEST_SEND off, the digest's sender says what it would send, and sends and records nothing", async () => {
  digestSetUp();
  await subscribe("a@example.org", "b@example.org");
  const off = sender({ DIGEST_SEND: "" });
  const result = await off.sendTown(run());
  assert.deepEqual([result.done, result.count], ["would_send", 2]);
  assert.equal(sent.length, 0);
  assert.equal(await store.digestSend("salem-ma-en"), null);
  assert.deepEqual(db.items("deliveries"), []);
  // Nor is an issue it didn't send a failure once its window has passed.
  now = new Date(DUE.getTime() + 6 * 3600_000 + 30 * 60_000);
  assert.equal((await off.sendTown(run())).done, "not_due");
  assert.ok(!logged.some((m) => m.startsWith("FAILED")));
});

test("an email SES doesn't take is tried again by the next run, and an address it refuses is suppressed", async () => {
  digestSetUp();
  await subscribe("a@example.org", "b@example.org", "c@example.org");
  refuse = (input) => ({
    "b@example.org": sesError("TooManyRequestsException", 429),
    "c@example.org": sesError("MessageRejected", 400, "Email address is on the suppression list for your account"),
  })[to(input)] || null;
  const first = await digestSender.sendTown(run());
  assert.equal(first.done, "failed");
  assert.ok(logged.some((m) => /^FAILED Digest salem-ma\.publick\.org: ".*" was sent to 1; of the rest, 1 weren't sent: the next run tries them again$/.test(m)));
  assert.ok(!logged.join("\n").includes("@example.org"));
  assert.equal((await store.subscriber("salem-ma-en", "c@example.org")).state, "suppressed");
  assert.equal((await store.digestSend("salem-ma-en")).state, "partial");
  // The next run sends b alone.
  sent = [];
  refuse = () => null;
  now = new Date(now.getTime() + 3600_000);
  const second = await digestSender.sendTown(run());
  assert.deepEqual([second.done, second.count, second.had], ["sent", 1, 1]);
  assert.deepEqual(sent.map(to), ["b@example.org"]);
});

test("a send that runs short of time puts the rest on the queue, and the rest is sent from there", async () => {
  digestSetUp();
  const emails = Array.from({ length: 250 }, (_, n) => `r${String(n).padStart(3, "0")}@example.org`);
  await subscribe(...emails);
  const result = await digestSender.sendTown(run(), () => (sent.length < 130 ? RESERVE_MS * 2 : RESERVE_MS - 1));
  assert.equal(result.done, "continued");
  assert.equal(sent.length, 130);
  // The queue's message names the town and week alone: where the send got to is kept in its record, not an address.
  assert.deepEqual(queued, [{ host: HOST, at: run().at, week: "2026-12-07" }]);
  assert.equal((await store.digestSend("salem-ma-en")).cursor, "r129@example.org");
  // Another run's message meanwhile leaves the send to its queue.
  assert.equal((await digestSender.sendTown(run())).done, "in_progress");
  const rest = await digestSender.sendTown(queued[0]);
  assert.deepEqual([rest.done, rest.count], ["sent", 250]);
  assert.deepEqual(sent.map(to).sort(), emails);
  // The same message again, delivered twice, finds the send done, and leaves it so.
  assert.equal((await digestSender.sendTown(queued[0])).done, "superseded");
  assert.equal((await store.digestSend("salem-ma-en")).state, "sent");
  assert.equal(sent.length, 250);
});

test("an email SES never answered may have gone, so it isn't sent again", async () => {
  digestSetUp();
  await subscribe("a@example.org", "b@example.org");
  refuse = (input) => (to(input) === "b@example.org" ? Object.assign(new Error("socket hang up"), { name: "TimeoutError" }) : null);
  assert.equal((await digestSender.sendTown(run())).done, "failed");
  assert.ok(logged.some((m) => m.startsWith("FAILED") && m.includes("1 had no answer from SES and may have gone")));
  sent = [];
  refuse = () => null;
  now = new Date(now.getTime() + 3600_000);
  assert.equal((await digestSender.sendTown(run())).done, "already_sent");
  assert.equal(sent.length, 0);
});

test("a subscription without its unsubscribe token's hash gets it before it's sent, so its link works", async () => {
  digestSetUp();
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "moved@example.org", state: "confirmed" } });
  await db.put({ TableName: "subscribers", Item: { list: "salem-ma-en", email: "x", state: "confirmed" } });
  const result = await digestSender.sendTown(run());
  assert.deepEqual([result.done, result.count, result.invalid], ["sent", 1, 1]);
  const token = digestToken("digest-secret", "salem-ma-en", "moved@example.org");
  assert.equal((await store.subscriber("salem-ma-en", "moved@example.org")).unsubscribe, sha256(token));
  await handler(event("/digest/unsubscribe", { query: `m=${token}&l=salem-ma-en`, headers: { origin: undefined } }));
  assert.equal(await store.subscriber("salem-ma-en", "moved@example.org"), null);
});

test("a week skipped, or an issue not sent in its window, is a failure, said once", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  // A week on, at the last try, the newest issue is still last week's.
  now = new Date(DUE.getTime() + 7 * 24 * 3600_000 + 5 * 3600_000 + 35 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "failed");
  assert.ok(logged.some((m) => m.includes("this week's issue isn't in its feed by its last try")));
  // An issue whose sends all failed, in the hour after its window.
  logged = [];
  refuse = () => sesError("SendingPausedException");
  now = new Date(DUE.getTime() + 35 * 60_000);
  await digestSender.sendTown(run());
  now = new Date(DUE.getTime() + 6 * 3600_000 + 35 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "failed");
  assert.ok(logged.some((m) => m.startsWith("FAILED") && m.includes("wasn't sent within 6 hours")));
  now = new Date(DUE.getTime() + 7 * 3600_000 + 35 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "not_due");
});

test("what became of a town is logged as information, and only a failure as an error", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  // Before its time: not_due, the usual answer, at INFO alone.
  now = new Date(DUE.getTime() - 3600_000);
  assert.equal((await digestSender.sendTown(run())).done, "not_due");
  now = new Date(DUE.getTime() + 35 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "sent");
  assert.deepEqual(logged, []);
  assert.ok(infos.some((m) => m.startsWith(`Digest ${HOST}: not_due`)), infos.join("\n"));
  assert.ok(infos.some((m) => m.startsWith(`Digest ${HOST}: sent`)), infos.join("\n"));
  // A failure is an error, and not information.
  infos = [];
  assert.equal((await digestSender.sendTown(run(new Date(now.getTime() - 50 * 60_000)))).done, "failed");
  assert.ok(logged.length === 1 && logged[0].startsWith(`FAILED Digest ${HOST}`), logged.join("\n"));
  assert.deepEqual(infos, []);
});

test("a list no one is on isn't a failure in the hour after its window", async () => {
  digestSetUp();
  now = new Date(DUE.getTime() + 6 * 3600_000 + 35 * 60_000);
  assert.equal((await digestSender.sendTown(run())).done, "no_subscribers");
  assert.ok(!logged.some((m) => m.startsWith("FAILED")));
});

test("a message long after its run, or for a hostname that isn't a site, sends nothing", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  // A message that waited on the queue: a failure, so a queue behind is seen.
  assert.equal((await digestSender.sendTown(run(new Date(now.getTime() - 50 * 60_000)))).done, "failed");
  assert.ok(logged.some((m) => m.startsWith("FAILED") && m.includes("waited 50 minutes on the queue")));
  assert.equal((await digestSender.sendTown({ host: "evil.example.org", at: now.toISOString() })).done, "not_a_site");
  objects[`sites/${HOST}/current.json`] = JSON.stringify(manifest({ "digest/feed.xml": undefined }));
  assert.equal((await digestSender.sendTown(run())).done, "no_digest");
  assert.equal(sent.length, 0);
});

test("a digest test goes to the addresses given alone, marked as a test, whatever DIGEST_SEND says", async () => {
  digestSetUp();
  await subscribe("a@example.org");
  const result = await sender({ DIGEST_SEND: "" }).test({ host: HOST, to: ["Tester@Example.org"] });
  assert.equal(result.sent, 1);
  assert.deepEqual(sent.map(to), ["tester@example.org"]);
  assert.equal(subject(sent[0]), "[Test] Salem Publick: Week of December 7, 2026");
  assert.equal(header(sent[0], "List-Unsubscribe"), undefined);
  assert.deepEqual(sent[0].EmailTags, [{ Name: "kind", Value: "digest-test" }, { Name: "list", Value: "salem-ma-en" }]);
  assert.ok(html(sent[0]).includes(`href="${ORIGIN}/digest/unsubscribe/"`));
  assert.deepEqual(db.items("deliveries"), []);
  const many = Array.from({ length: TEST_MAX + 1 }, (_, n) => `t${n}@example.org`);
  await assert.rejects(digestSender.test({ host: HOST, to: many }));
  await assert.rejects(digestSender.test({ host: HOST, to: ["not an address"] }));
});

// ---- The form behaviors' viewer function ------------------------------------------------

// As CloudFront runs it: one file, with no imports.
const VIEWER = readFileSync(new URL("./forms-viewer.js", import.meta.url), "utf8");
const formsViewer = await import(`data:text/javascript,${encodeURIComponent(`${VIEWER}\nexport { handler };`)}`);

test("the forms' viewer function stays within CloudFront Functions' limits", () => {
  assert.ok(Buffer.byteLength(VIEWER) <= 10 * 1024, `${Buffer.byteLength(VIEWER)} bytes`);
  assert.equal(VIEWER.match(/^import .*$/gm), null);
  for (const missing of ["setTimeout", "process.", "require(", "fetch("]) assert.ok(!VIEWER.includes(missing), missing);
  const code = VIEWER.replace(/^\s*\/\/.*$/gm, "");
  assert.ok(!/\bfor\s*\([^;]*?\bof\b/.test(code), "for...of");
  assert.ok(!code.includes("?."), "optional chaining");
});

test("the forms' viewer function passes on the site's hostname, and takes only a POST", () => {
  const request = (method, headers) => ({ version: "1.0", request: { method, uri: "/digest/subscribe", querystring: {}, headers, cookies: {} } });
  const out = formsViewer.handler(request("POST", {
    host: { value: "Salem-MA.publick.org:443" }, "x-publick-host": { value: "other.publick.org" },
    "x-publick-origin-secret": { value: "guess" }, origin: { value: ORIGIN },
  }));
  assert.equal(out.statusCode, undefined);
  assert.equal(out.headers["x-publick-host"].value, "salem-ma.publick.org");
  assert.equal(out.headers["x-publick-origin-secret"], undefined);
  assert.equal(out.headers.origin.value, ORIGIN);
  for (const method of ["GET", "HEAD", "OPTIONS", "PUT"]) {
    const refused = formsViewer.handler(request(method, { host: { value: HOST } }));
    assert.equal(refused.statusCode, 405, method);
    assert.equal(refused.headers.allow.value, "POST");
  }
});
