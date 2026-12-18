// The network's scheduler on AWS: what worker/scheduler.js does from Cloudflare's Cron Triggers, run from
// EventBridge Scheduler's schedules and an SQS queue (scheduler-lambda.mjs is the Lambda function around it).
//
// Each schedule invokes the function with {job, at}: `at` is the schedule's time (EventBridge Scheduler's
// <aws.scheduler.scheduled-time>), and `job` one of JOBS:
//   release     the engine's release (ENGINE_REPOSITORY's RELEASE_WORKFLOW), as at RELEASE_CRON;
//   engine      the network's engine pull request (ENGINE_WORKFLOW), as at ENGINE_CRON;
//   daily       a daily run of the network workflow (WORKFLOW), and any new sitemap submitted to Search Console;
//   recordings  the recordings run (RECORDINGS_WORKFLOW);
//   archive     the nightly document archive run (ARCHIVE_WORKFLOW), with its inputs' defaults;
//   coverage    the nightly archive coverage run (COVERAGE_WORKFLOW), for every state, as its inputs' defaults give;
//   home        the network workflow's home check (WORKFLOW with home_check, never daily): publick.org's homepage
//               rebuilt if a town launched since its last build. A town goes live in its first fetches on AWS Batch,
//               which no network run follows, so without it the homepage would list the town only the next morning.
//               And its status page built again while the daily runs on AWS Batch go on after the network run
//               that sent them. Its schedule fires every 20 minutes; a start is made only when publick.org's
//               home-check.json (HOME_CHECK_FILE, which the homepage's build writes) says there's something to do:
//               a town with a config not yet live, or the status page's refresh due (homeCheckDue). A file that
//               can't be read starts the check, which decides for itself, as before;
//   uptime      the uptime check, as at UPTIME_CRON, sent out in batches (below).
// The "network stopped" watch (scheduler.js watch) isn't here: it checks that this scheduler works, so it runs
// elsewhere.
//
// Starting a workflow once: each start first claims its job and time in the marks table (makeMarks), and starts
// nothing if the claim is already there, so a schedule delivered twice, or an invocation tried again, never starts
// a workflow twice. A start GitHub refuses gives its claim back, so the try after it may start it.
//
// The uptime check: the schedule's run reads the network's sitemap index (siteHosts: publick.org and each town in
// it) and puts the hosts on the queue in messages of UPTIME_BATCH, {run, batch, total, hosts}. Each message is a
// check of its own (check): its hosts' UPTIME_PATH (robots.txt, a few bytes every site serves, rather than the
// whole homepage), at most CHECKS_AT_ONCE at a time, each that fails tried once more after RETRY_MS. Each batch's
// result is written to the marks table under its run; the batch whose write completes the run, and wins the claim
// to report it, writes the "site down" issue for the whole run (scheduler.js reportDown). So one invocation's
// work stays the same whatever the number of towns: only the number of messages grows. A batch that arrives too
// late (STALE_MINUTES) is dropped: the next hour's check has its own.
//
// Switch: SCHEDULER_MODE "on" starts workflows and writes issues; "dry" (or anything else) logs what it would
// start and the sites it found down, and touches nothing on GitHub.
//
// makeScheduler({ env, secrets, enqueue, marks, now, log, sleep }) takes the environment (SCHEDULER_MODE,
// REPOSITORY, WORKFLOW, BRANCH, ENGINE_REPOSITORY, RELEASE_WORKFLOW, ENGINE_WORKFLOW, RECORDINGS_WORKFLOW,
// ARCHIVE_WORKFLOW, ALERT_ASSIGNEE, and optionally COVERAGE_WORKFLOW, SITEMAP_URL, SEARCH_CONSOLE_SITE and
// UPTIME_PATH); secrets(), which gives {github, searchConsole}: the GitHub token, or a GitHub App's key as JSON (githubToken), and the Search Console
// service account's JSON key, either empty if not set; enqueue(bodies), which puts up to QUEUE_BATCH messages on
// the uptime queue and throws if any isn't taken; the marks (makeMarks); the clock; the log; and a wait.
import { createPrivateKey, createSign } from "node:crypto";

import { RETRY_MS, reportDown, siteHosts, startHomeCheck, startRun, startWorkflow } from "../scheduler.js";
import { submitSitemaps } from "../search.js";
import { pool } from "./forms.mjs";

export const JOBS = ["release", "engine", "daily", "recordings", "archive", "coverage", "home", "uptime"];
// Hosts in one uptime message, and checked at once within it.
export const UPTIME_BATCH = 50;
export const CHECKS_AT_ONCE = 10;
export const UPTIME_PATH = "/robots.txt";
// How long one request for a site may take.
export const CHECK_TIMEOUT_MS = 10_000;
// The most messages one request puts on the queue (SQS's limit for SendMessageBatch).
export const QUEUE_BATCH = 10;
// An uptime message this long after its run isn't checked: the next run, an hour later, has its own.
export const STALE_MINUTES = 45;
// How long a start's claim and an uptime run's results are kept (DynamoDB's TTL removes them after).
export const MARK_DAYS = 3;
// The home check's file, beside the network's sitemap index (SITEMAP_URL's site): publick.org's scripts/build_home.py
// home_check() writes it with each build of the homepage.
export const HOME_CHECK_FILE = "/home-check.json";
const API = "https://api.github.com";

const minute = (date) => date.toISOString().slice(0, 16).replace("T", " ");

// A token for GitHub's API from the secret's value: a token as it is, or for a GitHub App, JSON with its app_id,
// installation_id and private_key (PEM, as GitHub gives it), from which an installation token is made, lasting
// an hour. Cached until 5 minutes before it ends.
let cachedAppToken = null;
export async function githubToken(value, now = new Date()) {
  const text = (value || "").trim();
  if (!text.startsWith("{")) return text;
  const app = parseSecret(text, "the GitHub App's key");
  if (cachedAppToken && cachedAppToken.key === text && cachedAppToken.until > now.getTime()) return cachedAppToken.token;
  const iat = Math.floor(now.getTime() / 1000) - 60;
  const encode = (v) => Buffer.from(JSON.stringify(v)).toString("base64url");
  const unsigned = `${encode({ alg: "RS256", typ: "JWT" })}.${encode({ iat, exp: iat + 540, iss: String(app.app_id) })}`;
  const signature = createSign("RSA-SHA256").update(unsigned).sign(createPrivateKey(app.private_key)).toString("base64url");
  const response = await fetch(`${API}/app/installations/${app.installation_id}/access_tokens`, {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${unsigned}.${signature}`,
      "User-Agent": "publick-scheduler",
      "X-GitHub-Api-Version": "2022-11-28",
    },
  });
  if (!response.ok) throw new Error(`making the GitHub App's token: HTTP ${response.status} ${await response.text()}`);
  const { token, expires_at: expires } = await response.json();
  cachedAppToken = { key: text, token, until: new Date(expires).getTime() - 5 * 60_000 };
  return token;
}

// A secret's JSON, or an error that doesn't quote it (JSON.parse's own message shows part of its input).
function parseSecret(text, what) {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`${what} isn't valid JSON`);
  }
}

// What failed in submitting sitemaps (search.js), from the error's `step` and `status` alone: never its message or
// name, which an error in reading or signing with the service account's key could fill with part of the key.
const SITEMAP_STEPS = {
  token: "Google refused the access token",
  list: "Search Console didn't list its sitemaps",
  submit: "Search Console refused a sitemap",
  index: "the network's sitemap index didn't load",
};
export function sitemapFailure(error) {
  const step = Object.hasOwn(SITEMAP_STEPS, error?.step) ? SITEMAP_STEPS[error.step] : "reading the key, or signing with it, failed";
  const status = Number(error?.status);
  return Number.isInteger(status) && status >= 100 && status < 600 ? `${step} (HTTP ${status})` : step;
}

// Why a site didn't answer UPTIME_PATH as it should, or null if it did.
// (robots.txt goes through the same manifest and bucket reads as any page, but a page's own file missing isn't seen.)
export async function hostProblem(host, path = UPTIME_PATH) {
  try {
    const response = await fetch(`https://${host}${path}`, {
      headers: { "User-Agent": "publick-uptime" },
      redirect: "manual",
      signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
    });
    const body = await response.text();
    if (response.status !== 200) return `HTTP ${response.status}`;
    if (path === UPTIME_PATH && !/user-agent/i.test(body)) return "an empty or wrong robots.txt";
    return null;
  } catch (error) {
    return error.name === "TimeoutError" ? `no answer in ${CHECK_TIMEOUT_MS / 1000} s` : error.message;
  }
}

// The marks table, through a DynamoDB document client's get, put, update and delete: each item keyed by `pk`,
// removed by its `expires` (TTL, in seconds). Starts are "start#<job>#<at>". An uptime run is "uptime#<run>", with
// the set of its batches done ("done") and "reported" while its issue is being written or once it is; each batch's
// sites down are an item of their own, "uptime#<run>#<batch>", so no item grows with the number of sites.
export function makeMarks({ db, table, now = () => new Date() }) {
  const expires = () => Math.floor(now().getTime() / 1000) + MARK_DAYS * 86_400;
  const conditionFailed = (error) => error?.name === "ConditionalCheckFailedException";
  return {
    // True if this call claimed the key, false if it was claimed before.
    async claim(key) {
      try {
        await db.put({ TableName: table, Item: { pk: key, expires: expires() }, ConditionExpression: "attribute_not_exists(pk)" });
        return true;
      } catch (error) {
        if (conditionFailed(error)) return false;
        throw error;
      }
    },
    async release(key) {
      await db.delete({ TableName: table, Key: { pk: key } });
    },
    // Records one batch's sites down; returns every batch's, once all `total` are in and this call claimed the
    // report, else null.
    async batchDone(run, batch, total, down) {
      const pk = `uptime#${run}`;
      await db.put({ TableName: table, Item: { pk: `${pk}#${batch}`, down, expires: expires() } });
      const { Attributes: item } = await db.update({
        TableName: table, Key: { pk },
        UpdateExpression: "ADD done :batch SET expires = if_not_exists(expires, :expires)",
        ExpressionAttributeValues: { ":batch": new Set([String(batch)]), ":expires": expires() },
        ReturnValues: "ALL_NEW",
      });
      if ((item.done?.size ?? 0) < total || item.reported) return null;
      try {
        await db.update({
          TableName: table, Key: { pk },
          UpdateExpression: "SET reported = :yes", ConditionExpression: "attribute_not_exists(reported)",
          ExpressionAttributeValues: { ":yes": true },
        });
      } catch (error) {
        if (conditionFailed(error)) return null;
        throw error;
      }
      const items = await pool(Array.from({ length: total }, (_, i) => i), 10,
        async (i) => (await db.get({ TableName: table, Key: { pk: `${pk}#${i}` } })).Item);
      return items.flatMap((it) => it?.down || []);
    },
    // Gives a run's report back when writing it failed, so the batch tried again writes it.
    async unreport(run) {
      await db.update({ TableName: table, Key: { pk: `uptime#${run}` }, UpdateExpression: "REMOVE reported" });
    },
  };
}

// Whether a home check has something to do, from the home check's file: {due, why}. Due when a town with a config
// isn't live yet (launch_pending: it may launch in its first fetches), or the status page's refresh_after has come;
// not when the file says neither. A file that can't be read, or doesn't say, is due: the check decides, as before.
export async function homeCheckDue(sites, url, now) {
  try {
    const response = await sites.fetch(url, { signal: AbortSignal.timeout(CHECK_TIMEOUT_MS) });
    if (!response.ok) return { due: true, why: `its file answered HTTP ${response.status}` };
    const check = await response.json();
    if (check?.launch_pending !== false) return { due: true, why: "a town may launch" };
    if (check.refresh_after === null) return { due: false };
    const after = new Date(check.refresh_after);
    if (Number.isNaN(after.getTime()) || after <= now) return { due: true, why: "the status page is due" };
    return { due: false };
  } catch (error) {
    return { due: true, why: `its file couldn't be read (${error?.name || "Error"})` };
  }
}

export function makeScheduler({ env, secrets, enqueue, marks, now = () => new Date(), log = console.log,
                                sleep = (ms) => new Promise((done) => setTimeout(done, ms)) }) {
  const live = env.SCHEDULER_MODE === "on";
  const path = env.UPTIME_PATH || UPTIME_PATH;
  const sites = { fetch: (url, init) => fetch(url, init) };

  // The environment scheduler.js and search.js read, with the secrets: only when live.
  async function workEnv() {
    const { github, searchConsole } = await secrets();
    if (!github) throw new Error("the scheduler's GitHub token isn't set");
    // Checked here, so a malformed key's error doesn't quote it in the log (search.js parses it again). A malformed
    // one is logged as a failure and left out: sitemaps aren't submitted, and the starts go on.
    let gsc = searchConsole || "";
    if (gsc) {
      try {
        parseSecret(gsc, "the Search Console key");
      } catch (error) {
        log("FAILED: the Search Console key isn't valid JSON: sitemaps aren't submitted");
        gsc = "";
      }
    }
    return { ...env, SITES: sites, GITHUB_TOKEN: await githubToken(github, now()), GSC_SERVICE_ACCOUNT_JSON: gsc };
  }

  const engineRepository = env.ENGINE_REPOSITORY || "publick-org/publick-engine";
  const starts = {
    release: { what: `${engineRepository}'s ${env.RELEASE_WORKFLOW || "release.yml"}`,
               start: (e) => startWorkflow(e, engineRepository, e.RELEASE_WORKFLOW || "release.yml") },
    engine: { what: `${env.REPOSITORY}'s ${env.ENGINE_WORKFLOW || "engine.yml"}`,
              start: (e) => startWorkflow(e, e.REPOSITORY, e.ENGINE_WORKFLOW || "engine.yml") },
    recordings: { what: `${env.REPOSITORY}'s ${env.RECORDINGS_WORKFLOW || "recordings.yml"}`,
                  start: (e) => startWorkflow(e, e.REPOSITORY, e.RECORDINGS_WORKFLOW || "recordings.yml") },
    archive: { what: `${env.REPOSITORY}'s ${env.ARCHIVE_WORKFLOW || "archive.yml"}`,
               start: (e) => startWorkflow(e, e.REPOSITORY, e.ARCHIVE_WORKFLOW || "archive.yml") },
    coverage: { what: `${env.REPOSITORY}'s ${env.COVERAGE_WORKFLOW || "coverage.yml"}`,
                start: (e) => startWorkflow(e, e.REPOSITORY, e.COVERAGE_WORKFLOW || "coverage.yml") },
    daily: { what: `a daily run of ${env.REPOSITORY}'s ${env.WORKFLOW}`, start: (e) => startRun(e) },
    home: { what: `a home check of ${env.REPOSITORY}'s ${env.WORKFLOW}`, start: (e) => startHomeCheck(e) },
  };

  // Starts one workflow, once for its job and time.
  async function start(job, at) {
    const { what } = starts[job];
    if (!live) {
      log(`DRY: would start ${what} (${job} at ${minute(at)} UTC)`);
      return { job, dry: true };
    }
    if (job === "home") {
      const url = new URL(HOME_CHECK_FILE, env.SITEMAP_URL || "https://publick.org/sitemap.xml").href;
      if (!(await homeCheckDue(sites, url, now())).due) {
        log(`home at ${minute(at)} UTC: no town waiting to launch and no status page due (${url}): not started`);
        return { job, started: false, idle: true };
      }
    }
    const work = await workEnv();
    const key = `start#${job}#${at.toISOString()}`;
    const started = await marks.claim(key);
    if (started) {
      try {
        await starts[job].start(work);
      } catch (error) {
        await marks.release(key);
        throw error;
      }
      log(`Started ${what} (${job} at ${minute(at)} UTC)`);
    } else {
      log(`${job} at ${minute(at)} UTC was started already: not again`);
    }
    if (job !== "daily") return { job, started };
    // With each daily run's start, new towns' sitemaps (search.js), whether this try started the run or an earlier
    // one did: submitting asks Search Console first, so a sitemap is never submitted twice. A failure is logged and
    // thrown, so the invocation is tried again and its alarm says so.
    try {
      const { submitted = [], skipped } = await submitSitemaps(work, now());
      log(skipped ? `Sitemaps: ${skipped}` : `Sitemaps submitted: ${submitted.length ? submitted.join(", ") : "none new"}`);
    } catch (error) {
      // Its message isn't logged or thrown: an error in reading or signing with the service account's key could
      // quote part of the key. The step and the HTTP status are enough to start from.
      const reason = sitemapFailure(error);
      log(`FAILED: submitting sitemaps to Search Console: ${reason}`);
      throw new Error(`submitting sitemaps to Search Console: ${reason}`);
    }
    return { job, started };
  }

  // The uptime check's run: the hosts, put on the queue in batches.
  async function planUptime(at) {
    let hosts;
    try {
      hosts = await siteHosts({ ...env, SITES: sites });
    } catch (error) {
      // No sitemap: the homepage at least, which serves it, is down; reported as scheduler.js does.
      const home = new URL(env.SITEMAP_URL || "https://publick.org/sitemap.xml").host;
      // As a run of one batch, so a schedule delivered twice reports once.
      const run = at.toISOString();
      const down = [{ host: home, problem: `its sitemap didn't load (${error.message})` }];
      const all = await marks.batchDone(run, 0, 1, down);
      return all ? report(all, run) : { job: "uptime", down };
    }
    const run = at.toISOString();
    const batches = [];
    for (let i = 0; i < hosts.length; i += UPTIME_BATCH) batches.push(hosts.slice(i, i + UPTIME_BATCH));
    const bodies = batches.map((batch, i) => ({ run, batch: i, total: batches.length, hosts: batch }));
    for (let i = 0; i < bodies.length; i += QUEUE_BATCH) await enqueue(bodies.slice(i, i + QUEUE_BATCH));
    log(`Uptime ${minute(at)} UTC: ${hosts.length} sites in ${bodies.length} batches`);
    return { job: "uptime", sites: hosts.length, batches: bodies.length };
  }

  // The whole run's sites down, written to the "site down" issue; if that fails, the report is given back, so the
  // batch's try again writes it.
  async function report(down, run) {
    const at = new Date(run);
    const list = down.map((s) => `${s.host} (${s.problem})`).join(", ");
    log(down.length ? `Uptime ${minute(at)} UTC: down: ${list}` : `Uptime ${minute(at)} UTC: every site loaded`);
    if (!live) return { down, dry: true };
    try {
      await reportDown(await workEnv(), down, at, `from AWS, at ${path}`);
    } catch (error) {
      await marks.unreport(run);
      throw error;
    }
    return { down };
  }

  return {
    // A schedule's invocation: {job, at}.
    async run({ job, at }) {
      if (!JOBS.includes(job)) throw new Error(`no job "${job}": one of ${JOBS.join(", ")}`);
      // The schedule's time names each start's claim: without it, a schedule delivered twice would start twice.
      if (!at && live) throw new Error(`the ${job} job needs its schedule's time, "at"`);
      const when = new Date(at || now());
      if (Number.isNaN(when.getTime())) throw new Error(`"${at}" isn't a time`);
      return job === "uptime" ? planUptime(when) : start(job, when);
    },

    // One uptime message: its hosts checked, and the run's issue written by the batch that completes it.
    async check({ run, batch, total, hosts }) {
      const at = new Date(run);
      if (now() - at > STALE_MINUTES * 60_000) {
        // The run can't be reported without it: logged as a failure, which the infrastructure's alarm counts.
        log(`FAILED: uptime ${minute(at)} UTC: batch ${batch} of ${total} came too late, not checked; that hour isn't reported`);
        return { stale: true };
      }
      const problems = async (list) => (await pool(list, CHECKS_AT_ONCE, async (host) => ({ host, problem: await hostProblem(host, path) })))
        .filter((s) => s.problem);
      let down = await problems(hosts);
      if (down.length) {
        await sleep(RETRY_MS);
        down = await problems(down.map((s) => s.host));
      }
      const all = await marks.batchDone(run, batch, total, down);
      return all ? report(all, run) : { batch, down };
    },
  };
}
