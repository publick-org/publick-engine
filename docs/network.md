# Running a network of towns

Many towns run from one repository, sharing settings and served from one bucket by a Cloudflare Worker. This is how the Publick network runs, and its repository, [publick-org/publick.org](https://github.com/publick-org/publick.org), is a working example. A single town doesn't need it: see [Running a town on its own](stand-alone.md).

## Settings shared by a network's towns

In a network repository, what many towns have in common is written once, in two optional files at the network's root, and each town's config keeps only what is its own:

```
defaults/network.toml       What every town shares: [summaries] model, effort and prices, the documents bucket
                            ([storage]), GoatCounter ([analytics]), the footer's network name, 311 and digest settings
defaults/states/<st>.toml   What every town in one state shares, picked by the town's [town] state_abbr ("MA" is
                            defaults/states/ma.toml): the state's name, its Census and BLS codes, its laws' terms
```

A town's own file wins over its state's, and its state's over the network's (`pipeline/config.py`):

- **Tables merge key by key**, nested ones too; any other value, an array included (`languages`), is replaced whole. Arrays of tables (`[[sections]]`, `[[officials.bodies]]`, `[[glossary]]`, `[freshness] sources`) are each town's alone: a layer can't set them.
- **A layer fills in a table only when the town's own file has it**, since a table turns its source on: the network's `[seeclickfix]` settings complete each 311 town's own `[seeclickfix]` (its `organization_id` and `report_url`) and never give 311 to a town without one, and an empty `[digest]` takes the network's email signup. `[terms]` and `[strings]` go to every town: they're wording looked up by key.
- **`[terms]`** holds the glossary by English term (`pipeline/glossary.py`). A term given as a table has a column for each language, its wording and its definition there: `[terms."warrant article"]` with `en = { definition = "..." }` and `es = { term = "artículo de la convocatoria (warrant article)", definition = "..." }` (and, for a term written other ways, `also`, a list, or `pattern`, a regular expression). Another language is another column. A term given so is in the glossary of every town that takes the layer: the town's glossary page (`/meetings/glossary/`, in each language), the "Terms used here" on its meeting pages, a link from each term's first use on a meeting page or the past meetings page, and the translator's words. A term given as a string is a definition alone, for a `[[glossary]]` entry to take, with its translation in the same layer's `[strings.es]`. A town's `[[glossary]]` entry with no `definition`, only its `term` (and `bodies`, if any), takes the definition from its state's or the network's `[terms]`; an entry with its own `definition` keeps it, and wins over the layers' term of the same name.
- A town can't remove a key a layer sets; it sets its own value.
- **Checked when loaded:** a layer may set only the keys in `LAYER_KEYS` (`pipeline/config.py`), with their types, and anything else in a layer file stops the load with the file and the key ("defaults/network.toml: [summaries] modle isn't a setting a layer can have; did you mean model?"). A town's file may have only the tables the engine reads (`TABLES`), and the keys layers carry are type-checked in a town's file too. Each module still checks its own table's keys.

A town in its own repository has no layers and is read as before. A town folder outside the network's `towns/` (a copy) finds them through `PUBLICK_NETWORK_DIR`. To see a town's config as the engine does, each value with the file it came from:

```sh
PUBLICK_TOWN_DIR=towns/<town>-<state> python -m pipeline.config show
```

A change to `defaults/network.toml` rebuilds every town in the network's run, and one to `defaults/states/<st>.toml` that state's towns (`pipeline/network.py`, `changed_towns`).

## Serving many sites from one bucket

GitHub Pages serves one custom domain per repository. A network that runs many towns from one repository publishes each built site to a Cloudflare R2 bucket instead, and one Cloudflare Worker (`worker/index.js`) serves them all, choosing the site by hostname:

```sh
python -m pipeline.deploy publish [--town <town>] [--site _site] [--domain <domain>]   # the site goes live at its config's domain
python -m pipeline.deploy rollback [--town <town>] [--build <build>] [--domain <domain>] # back to the previous build, or a named one
python -m pipeline.deploy prune [--keep 10] [--dry-run] [--domain <domain>]  # delete old builds and unused files: every site's, or one's
python -m pipeline.deploy check [--town <town>] [--site _site] [--domain <domain>]  # wait until the live homepage is the build just published
```

`--domain` names the site by its address instead of by its town's config, as the network's rollback does. The build's moved pages (`redirects.json`: a meeting's or board's old address, to its page now) go in the manifest rather than the bucket, and the Worker answers each with a 301, cached for five minutes like a page, so a rollback takes effect as quickly; publishing refuses a redirect to a page the build doesn't have. Files are stored once by content and shared across sites, so a daily publish uploads only what changed. With `SITES_BLOBS=site`, each site's files are stored under its own folder instead (`sites/<domain>/blobs/`), so `prune --domain` can delete a site's unused files without reading any other site's. Each build's manifest says which, and the Worker reads its files from there, so a site can change with any publish; its first publish after the change uploads every file. A site goes live with one write, after all its files are uploaded. See `pipeline/deploy.py` for the bucket layout.

Under load, the Worker keeps each file's content in Cloudflare's cache in each data center after its first read (files are named by their content's hash, so a cached copy is never out of date), so a busy page is read from the bucket once per data center, not once per visit. If the bucket can't be read, a site keeps being served from the manifest last read, and otherwise the visitor gets a plain 503 with `Retry-After`, never Cloudflare's error page. Every page is sent with HSTS, `nosniff`, and `frame-ancestors 'self'` (no other site may frame it), which the pages' own `<meta>` Content-Security-Policy can't set. Each request runs the Worker, pages and their files alike, across every site, so the account's Workers plan must allow the network's daily requests.

GitHub starts scheduled workflows when it can, sometimes hours late. A network can start its daily runs on time with a second Worker, `worker/scheduler-index.js`: on each Cron Trigger it starts the network workflow through GitHub's API (a daily run, which takes only the towns that are due, so extra starts do nothing), and it opens an issue if the status page shows no daily run has finished for 30 hours. Two more triggers (`RELEASE_CRON`, `ENGINE_CRON`) start this engine's release and the network's engine pull request each morning (so the token also needs Actions read and write on the engine's repository), `DIGEST_CRON` sends the weekly digest (see [The email](site.md#the-email)), and `UPTIME_CRON` (`50 * * * *`) loads every site's homepage, publick.org's and each town's in its sitemap, through the sites Worker, and opens a "site down" issue for any that fails twice, closing it when all load again. It needs a GitHub token that can start the workflow and open issues, and the account needs a `workers.dev` subdomain for Cron Triggers, even though the Worker has no address of its own. See `worker/scheduler.js`, and the network repository's `wrangler.scheduler.toml`.

Setup, once for the network:

1. **Create a bucket** for sites (**R2 object storage → Create bucket**), separate from the documents bucket and with no public address: only the Worker reads it.
2. **Create an API token** with *Object Read & Write* on that bucket only. Set the secrets `SITES_ACCESS_KEY_ID` and `SITES_SECRET_ACCESS_KEY`, and `SITES_ENDPOINT` (`https://<account id>.r2.cloudflarestorage.com`) and `SITES_BUCKET`. On Amazon S3, `SITES_ENDPOINT` is the region's (`https://s3.<region>.amazonaws.com`) and `SITES_REGION` is set to that region too (R2 needs none: it takes `auto`, the default). Or, on Amazon S3, leave out `SITES_ENDPOINT` and the keys, set `SITES_REGION`, and set `SITES_CREDENTIALS=default` to use the job's own AWS credentials (such as a role it assumes through GitHub's OIDC). Without it, missing keys are an error, never whatever credentials the job has.
3. **Deploy the Worker** from `worker/index.js` with an R2 binding named `SITES` to that bucket.
4. **Route the sites to it:** a proxied (orange cloud) DNS record for each site's hostname, or one wildcard such as `*.example.org`, and a Worker route such as `*.example.org/*`. A site's specific DNS record takes precedence over the wildcard, so delete a town's GitHub Pages `CNAME` to move it to the Worker.

### Serving the bucket through CloudFront

The same bucket, on Amazon S3, can be served by Amazon CloudFront instead of the Worker, a site at a time, with the same answers to every GET and HEAD (`worker/serving.cases.js` holds both to them). The forms the Worker answers (the digest's signup and address alerts, both POSTs) and the documents host aren't answered here: a distribution sends those paths to the Worker with cache behaviors of their own. The code is in `worker/edge/`:

- **`viewer.js`**, a CloudFront Function on viewer request, answers what needs no files: another method (405), `www.` (301 to the bare hostname), the language switch (`?lang`, 302 with its cookie), and the homepage for a visitor who asks for another language (302). It looks up each hostname in a KeyValueStore, `"<build> <languages>"` (an unknown one is "No site here.", 404), and rewrites the path to `/<host>/<build>/<path>`, so each build is cached on its own and a publish or rollback needs no purge.
- **`origin.mjs`**, a Lambda@Edge function on origin request, runs when the cache has no answer. It reads the build's manifest (once per instance; a build never changes), answers redirects and each site's 404 page itself, and sends the rest to the bucket for the file's blob, with its content type and `Cache-Control` as S3's `response-content-type` and `response-cache-control`. A homepage in more than one language is made here too, with `Vary`; a page too large for an answer made by Lambda@Edge (1 MB) is the bucket's, without `Vary` or, for a 404 page, as plain text.
- **`updater.mjs`**, a Lambda function on the queue of the bucket's notices of `sites/*/current.json`, writes each changed site's value to the store, as the bucket has it when read, in batches of up to 50. Batches may run at once: each write names the store's version from before its sites were read, and one that another write came after reads them again, so an older build is never written over a newer one. Its event source mapping needs ReportBatchItemFailures, so only the messages whose sites failed come back. Every write is conditional on the one store's version, so writers at once mostly wait on each other: keep its concurrency low (the mapping's maximum concurrency at its least, 2) and its batches large, with a batching window, so each write carries many sites.
- **`lambda.mjs`** gives the two Lambda functions S3 and the store, from the AWS SDK.

Each release attaches the files to deploy: `edge-viewer.js`, the Function's code, and `edge-lambda.mjs`, the Lambda package's code with the AWS SDK clients it uses in one file (both functions: `lambda.originRequest` and `lambda.updateStore`; Lambda@Edge's package adds its `config.json`). The release notes give each file's SHA-256. They're built by the engine tests' run of the released commit (`cd worker/edge && npm ci --ignore-scripts && node build.mjs`, from `worker/edge/package-lock.json`), and the same lock builds the same files. A release published by hand has none.

The distribution's cache key is the path and the whole query string, as the redirects keep the query; its cache policy keeps every answer for a year, since a build's answers never change, while the `Cache-Control` browsers see is the one above. The default cache behavior allows every method, so the viewer function answers any but GET and HEAD with a 405, as the Worker does. The bucket is reached through origin access control, so a missing file is a 403: the distribution's error responses answer a 403 or 5xx from the bucket with a plain 503 and `Retry-After: 60`, as the Worker does, and keep it for no time (an error caching minimum TTL of 0), so a site is served again as soon as the bucket answers. A response headers policy adds HSTS, `nosniff`, `Referrer-Policy`, `Permissions-Policy` and the framing headers. `node --test worker/edge/edge.test.js` runs the serving cases through a model of CloudFront.

## What broke: the daily alert by cause

After each daily run the network's workflow updates one issue for every town that needs attention (`python -m pipeline.network behind`): a town without a good update in the last 30 hours, a figure whose checks keep failing, a correction to check again, a problem with its agenda item actions. The table lists each town with what its last run says went wrong. Above it, a "What broke" section groups those towns by cause (`pipeline/alerts.py`), so one platform failing for many towns is one line, not a line per town:

```
1. **Finalsite**: answered with a browser check (HTTP 403), since Dec 1; 6 towns (finalsite0-ma, finalsite1-ma, page2-ma and 3 more). **still broken after 7 days**.
2. **CivicClerk**: HTTP 500, since Dec 7; 1 town (bristol-ct). ongoing, 1 day.
3. **school district's website ([page_meetings] reader)**: timed out, since Dec 8; 1 town (nashua-nh). **new**.
4. Corrections: no longer shown, to check again; 1 town (malden-ma), waiting since Dec 8. New.
5. City budget: figure due; 3 towns (bristol-ct, hamden-ct, wallingford-ct), due since Dec 1.
```

- **A cause** is the source's platform, or its reader when the platform isn't known, and the kind of error: a browser check, a network block (a bot manager's or firewall's own 403 page in front of the site, such as Akamai's "Access Denied"; `pipeline/http.py` is_network_block, held and said like a browser check by `pipeline/browser_checks.py`), an HTTP status, a timeout, a reader error, nothing new, a figure due, and so on. A failed fetch's kind comes from its update step (`error_kind` and `error_status`, `pipeline/update.py`, from the requests `pipeline/http.py` notes as failed), and its source from the address it was refused at: the config table with a URL on that host. A calendar of the town's meetings step that fails is noted with its own config table and kind of error (`failed_sources`, such as `schedule_meetings` with a reader error), and is a cause of its own; the step's error is a further cause only for what those notes don't account for: the step stopped at its time limit (never put on a calendar that noted its own failure), or a browser check that no failed calendar noted. A source behind because its step failed is that cause, not another line.
- **The platform** is the reader's own (the Finalsite reader's, `platform` in `pipeline/meeting_sources.py`; CivicClerk's for `[meetings.civicclerk]`). For a reader of any site (a page of links, a schedule), it's the platform the site's host was last seen on (`pipeline/platforms.py`): each page a reader gets is checked for its platform's own marks (Finalsite's files host and template classes, `SITE_MARK` in its reader module), as are the addresses of the town's saved documents (a file in Finalsite's resource manager, `URL_MARK`), and each fetching run keeps every host's last one in the town's `data/run.json` (`platforms`). A site that answers with a browser check shows none of that, so its platform is the one its good fetches saw. A `platform` key in the source's table (`platform = "Finalsite"`) wins over both. A host never seen on a platform is grouped by its reader.
- **Most urgent first:** a source failing the same way for three or more towns of one platform or reader, then a town's own meetings listings (and its site's build, checks and publish), a single source, checks that need a person's eye, and figures due.
- **New, worse, ongoing:** each fetching run keeps, in the town's `data/run.json`, the problems it found and when each was first found (`problems_since`), so nothing grows with the network but the run records. A cause is new when every town's problem first put it in the issue in the last day, worse when some did and others are older, and ongoing otherwise; after three days ongoing a failure's line says it's still broken. A figure due and a check waiting for a person are slow by nature: their lines say "due since" or "waiting since", never in bold, and they're never escalated or worse.
- **Bounded:** ten cause lines, three towns named on each, and the rest counted; the table lists 100 towns and counts the rest. With 5,000 towns and one platform failing for 300 of them, the section's first line names the platform, the kind of error and three of the towns "and 297 more", up to nine more causes follow, and one line counts the rest.
- **The comment** after each update names each cause new to the issue or reaching more towns than it said (a hidden mark on each line keeps its key and town count), since an edit sends no email.

`python -m pipeline.network alerts --root . --json` prints every cause, uncapped, with its towns, its severity, since when, and `new`, `worse` and `escalated` fields, for a check that should hear only of what's new or worse.

## Address alerts

A town with `[alerts] follow = true` has a follow form on its street lookup, which the sites Worker answers (`worker/alerts.js`), keeping each follow in a D1 database and sending email through Postmark. Setup, once for the network:

1. **Create the database:** `npx wrangler d1 create <name>`, then apply the schema: `npx wrangler d1 execute <name> --remote --file worker/alerts.sql` (each statement can be run again). Bind it to the sites Worker as `ALERTS_DB`.
2. **Set up the email service:** a Postmark server, a sending domain with its DKIM and Return-Path records, and the server's token as the sites Worker's secret `POSTMARK_TOKEN`. Set `ALERTS_FROM`: the sending address (`alerts@your.domain`), or the domain alone (`@your.domain`) for an address for each town there, its name without the state (`salem@your.domain` for salem-ma). Each email is from its site's name at it, and optionally `ALERTS_STREAM` (the message stream, `outbound` by default) and `ALERTS_MAILING_ADDRESS` (the postal address in each email's footer).
3. **Set two secrets** on the sites Worker, each a long random string: `ALERTS_TOKEN_SECRET`, which makes each reader's link to their own page and their unsubscribe link, and `ALERTS_HOOK_SECRET`, which the network's run sends to start a town's alerts.
4. **Send after each publish:** after a town's site is published, post to `https://<the town's host>/alerts/send` with `Authorization: Bearer <ALERTS_HOOK_SECRET>`. The Worker reads the site's `/streets/mentions.json`, emails each reader the mentions posted since the town's last send, and answers with what it sent; a send already made that day for the town waits for the next day's.

The first send for a town starts from that moment: mentions already listed aren't sent. A reader who unsubscribes, or stops their last alert, is deleted with everything about them, as is one Postmark won't send to again (a hard bounce or a spam complaint, its error 406). Changing `ALERTS_TOKEN_SECRET` changes every reader's links, so the old ones stop working.

