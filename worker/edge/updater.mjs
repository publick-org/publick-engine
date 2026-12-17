// Keeps the viewer function's KeyValueStore (viewer.js) in step with the sites bucket: for each site, its
// live build and its languages besides English, "<build> <languages>", from sites/<host>/current.json.
//
// A Lambda function on an SQS queue that the bucket's notices of sites/*/current.json written or deleted are
// sent to. Each batch of notices is read as which sites changed, never what they say: each site's current.json
// is read as it is now, so notices out of order, repeated or late leave the store as the bucket is.
//
// Several batches may run at once. Each write names the store's ETag (its version) as it was before the sites
// were read, and succeeds only if no other write came since: so what it writes was read after every write
// before it, and a batch that read a site before a publish can't write over one that read it after. The ETag
// a write returns is kept for the instance's next batch, whose sites are read after it, so a batch reads the
// ETag (DescribeKeyValueStore, a request of its own) only when it has none: the instance's first batch, or
// after a write that failed. If another writer came in between, the kept ETag is out of date and the first write
// meets a conflict: the ETag and the sites are read again at once, with no wait and none of its tries used. On
// any other conflict, the same after a wait. A site whose current.json is gone (removed from the bucket) is deleted
// from the store. The store is written in as few requests as can hold the batch (MAX_KEYS a request), since
// each costs.
//
// makeUpdater({ getObject, store, sleep }) takes the bucket's reader, getObject(key): the body as a string, or
// null; the store's writer: store.etag() its ETag now, store.update({ ifMatch, puts, deletes }) the new ETag,
// throwing an error with conflict: true if ifMatch isn't the store's (lambda.mjs gives them AWS's); and
// sleep(ms), the wait between tries.
import { FORMAT, siteLanguages } from "../sites.js";

export const MAX_KEYS = 50;
const CURRENT = /^sites\/([^/]+)\/current\.json$/;
// Tries a write gets while other writes keep coming first, each after a wait of up to BACKOFF_MS times its
// number, at random, so writers at once spread out.
const TRIES = 8;
const BACKOFF_MS = 100;

// The store's value for a site: its live build, then its languages besides English.
export function siteValue(manifest) {
  return [manifest.build, ...siteLanguages(manifest.files)].join(" ");
}

// The hostnames of the sites the SQS messages' S3 notices are about, each with the messages naming it.
export function changedSites(records) {
  const sites = new Map();
  for (const record of records) {
    let notices;
    try {
      notices = JSON.parse(record.body).Records || []; // S3's own test notice has none
    } catch {
      continue;
    }
    for (const notice of notices) {
      let key;
      try {
        key = decodeURIComponent(String(notice.s3?.object?.key || "").replace(/\+/g, " "));
      } catch {
        continue; // No key of ours is encoded wrong.
      }
      const match = CURRENT.exec(key);
      if (!match) continue;
      // Hostnames are lowercase, as the viewer reads them; a key that isn't names no site the edge serves,
      // and reading it lowercased would find nothing and delete the site of that name.
      const host = match[1];
      if (host !== host.toLowerCase()) continue;
      if (!sites.has(host)) sites.set(host, new Set());
      sites.get(host).add(record.messageId);
    }
  }
  return sites;
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function makeUpdater({ getObject, store, log = console.error, sleep = pause }) {
  let etag = null;

  // The store's value for a site as the bucket has it now: null to delete it, undefined to leave it.
  async function current(host) {
    const text = await getObject(`sites/${host}/current.json`);
    const manifest = text === null ? null : JSON.parse(text);
    if (manifest && manifest.format !== FORMAT) {
      // The edge can't serve it, and serves the build before until it can.
      log(`${host}: manifest format ${manifest.format}, the edge reads ${FORMAT}; left as it was`);
      return undefined;
    }
    return manifest ? siteValue(manifest) : null;
  }

  // Read the store's ETag, then each of the changes again; a site that can't be read is tried again later.
  // False if the store can't be read.
  async function reread(changes, failed) {
    try {
      etag = await store.etag();
    } catch (error) {
      log(`reading the store: ${error.message}`);
      etag = null;
      return false;
    }
    await Promise.all(changes.map(async (change) => {
      try {
        change.value = await current(change.host);
      } catch (error) {
        log(`${change.host}: ${error.message}`);
        change.value = undefined;
        for (const id of change.messages) failed.add(id);
      }
    }));
    return true;
  }

  // Write the changes in requests of MAX_KEYS, each on the ETag the store had before they were read. kept: the
  // first is on an ETag kept from an earlier batch, whose conflict is only that it's out of date.
  async function writeAll(changes, failed, kept) {
    let attempt = 1;
    for (let i = 0; i < changes.length;) {
      const batch = changes.slice(i, i + MAX_KEYS);
      const ready = batch.filter((c) => c.value !== undefined);
      try {
        if (ready.length) {
          etag = await store.update({
            ifMatch: etag,
            puts: ready.filter((c) => c.value !== null).map((c) => ({ key: c.host, value: c.value })),
            deletes: ready.filter((c) => c.value === null).map((c) => ({ key: c.host })),
          });
        }
        i += MAX_KEYS;
        attempt = 1;
        kept = false;
        continue;
      } catch (error) {
        if (error.conflict && kept) {
          // A write by another instance since this one's last: read again at once, and no try used.
          kept = false;
        } else if (error.conflict && attempt < TRIES) {
          // Another write since these were read: they're read again after its ETag.
          await sleep(Math.random() * BACKOFF_MS * attempt);
          attempt++;
        } else {
          log(`writing ${batch.length} sites to the store: ${error.message}`);
          for (const change of batch) for (const id of change.messages) failed.add(id);
          // The write may have been made all the same: the next is on the ETag read again.
          etag = null;
          i += MAX_KEYS;
          attempt = 1;
        }
      }
      if (i < changes.length && !(await reread(changes.slice(i), failed))) {
        for (const change of changes.slice(i)) for (const id of change.messages) failed.add(id);
        return;
      }
    }
  }

  // The handler, for SQS with ReportBatchItemFailures turned on in the event source mapping (without it, the
  // failures returned are taken as successes): a message whose site couldn't be read or written is tried
  // again, and only it.
  return async function handler(event) {
    const sites = changedSites(event.Records || []);
    const failed = new Set();
    if (!sites.size) return { batchItemFailures: [] };
    // The ETag first, the one this instance's last write returned or else read now: the sites are read after it.
    const kept = etag !== null;
    if (!kept) {
      try {
        etag = await store.etag();
      } catch (error) {
        log(`reading the store: ${error.message}`);
        return { batchItemFailures: [...sites.values()].flatMap((ids) => [...ids]).map((itemIdentifier) => ({ itemIdentifier })) };
      }
    }
    const changes = [];
    await Promise.all([...sites].map(async ([host, messages]) => {
      try {
        changes.push({ host, messages, value: await current(host) });
      } catch (error) {
        log(`${host}: ${error.message}`);
        for (const id of messages) failed.add(id);
      }
    }));
    changes.sort((a, b) => a.host.localeCompare(b.host));
    await writeAll(changes, failed, kept);
    return { batchItemFailures: [...failed].map((itemIdentifier) => ({ itemIdentifier })) };
  };
}
