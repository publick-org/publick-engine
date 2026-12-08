# Documents and cost records

Where agenda and minutes PDFs, a 311 town's large data files, and the AI summaries' cost records are kept, so the repository stays small and its data public.

## Document storage

Agenda and minutes PDFs average well over a megabyte, and git keeps every version forever, so a repository that holds them only grows: one holding every town's, as a network's does, would soon be too large to clone quickly (and a GitHub Pages site may be at most 1 GB). Without a `[storage]` table they're committed under `data/meetings/` and copied into the site, which works for a small or short-lived town. With one, they go to an S3-compatible bucket and pages link to the bucket's public address. Git keeps each document's text, summary and SHA-256 hash, so the site is still rebuilt entirely from the repository.

A 311 town with a `[storage]` table also keeps its `data/311/requests.json` and `scorecard.json` in the bucket, under `<prefix>/data/` (`pipeline/bucket_data.py`), since each daily run rewrites much of them: in git, 311 was four fifths of what a network's repository grew by. A step that reads them (the 311 steps, the build, the freshness check) downloads each one missing from `data/` from the bucket's public address, with no keys, so a pull request's build or a local one shows the latest; `fetch_311` and `compute_311` save them back, with the keys. `fetch_311` reads the bucket's copy first, and stops rather than start again from nothing when the town's `311/status.json` says it had requests. Where its sync has got to, `311/sync.json`, stays in git with `status.json`, and is written only after `requests.json` is saved to the bucket, so it's never ahead of it. A network repository then ignores the two files in git (its `.gitignore`), once a daily run on this engine has saved them to the bucket. They're public, as they were in git.

One bucket can serve several towns, each under its own `prefix`. Cloudflare R2 is the suggested host: no charge for downloads, and the first 10 GB are free. Steps 1–3 are done once per bucket; each town then needs step 4, and step 5 if it already has PDFs in git.

1. **Create the bucket** in Cloudflare: **R2 object storage → Create bucket**.
2. **Give it a public address:** the bucket's **Settings → Custom Domains → Add**, e.g. `files.example.org`. The domain's DNS must be on Cloudflare, in the same account. The bucket's `r2.dev` address is rate-limited and meant only for testing.
3. **Create an API token:** **R2 object storage → API Tokens → Manage → Create Account API token**, with *Object Read & Write* on that bucket only. Save its access key ID and secret as the secrets `STORAGE_ACCESS_KEY_ID` and `STORAGE_SECRET_ACCESS_KEY`.
4. **Add the table** to `config/<town>.toml`, with the account ID from the R2 overview page:

   ```toml
   [storage]
   endpoint = "https://<account id>.r2.cloudflarestorage.com"
   bucket = "<bucket name>"
   public_url = "https://files.example.org"
   prefix = "<town>"   # optional; defaults to the config file's name
   ```

   The default is the config file's name (`gloucester`), so a town in a network sets its folder's name, `<town>-<state>`, to keep two towns' files apart.

5. **Run the workflow.** New PDFs go straight to the bucket. The **Move saved documents to storage** step uploads the ones already in `data/meetings/`, checks each copy, and commits their removal. Until a file is moved, the site keeps linking to its copy in the repository.

The files remain in the repository's git history. Shrinking the history means rewriting it, which is a separate decision.

**Search engines.** A saved PDF found in a search takes the reader to the file, not the meeting's page with its summary. Sites served by the network's Worker (`worker/sites.js`) can name each PDF's meeting page as its canonical address, in a `Link` header, so search engines list the page instead: each build lists its town's saved PDFs and their pages (`document-pages.json`), which `pipeline/deploy.py` stores in the sites bucket under `files/<host>/<prefix>.json` when it publishes the town's own site (not a preview), for a bucket at the root of its address and a `prefix` of one part, and the Worker adds the header for a hostname in its `FILES_HOSTS` variable, passing every request there through to the bucket. To turn it on, set `FILES_HOSTS` (e.g. `files.example.org`) in the Worker's `[vars]`, deploy it, and then route the bucket's hostname to the Worker (**Workers Routes**). Previews list none.

## Cost records

What each request to the model costs is written to a log as it's answered, and each month's totals are made from it (`pipeline/cost_log.py`); a network's daily runs share one monthly budget by those totals. A repository whose data is public shouldn't publish them, so they're kept out of git, and the records saved in a town's data folder don't carry them: a summary, transcription, translation, or batch of drafts keeps its model, prompt version, and time, but not its cost or token counts, and one saved before with them loses them when it's saved again (`cost_log.without_costs`), as does a recording's transcript in `data/meetings/recordings.json`:

- **With a private store**: an S3-compatible bucket that nothing serves, set by the secrets `PRIVATE_ENDPOINT`, `PRIVATE_BUCKET`, `PRIVATE_ACCESS_KEY_ID` and `PRIVATE_SECRET_ACCESS_KEY`. Each town's costs are under `costs/<town>/` (its `[storage]` prefix, or its config's name): one object for each run's lines in a month (merged into one once a month has 20), and the ledger, `summary-costs.json`. Each line is appended to a copy on disk (`data/costs/pending/`, flushed) and then uploaded, so a run stopped at any moment, even with its machine, has counted every request but the one in flight; a copy that couldn't be uploaded goes up with the job's next step. The network's budget reads one object a month, `costs/_network/<YYYY-MM>.json`, each town's cost so far, which each run keeps up to date with conditional writes, rather than every town's ledger.
- **Without one**: the same lines in `data/costs/`, whose own `.gitignore` keeps them out of git, and the ledger in `data/summary-costs.json`, as before. A town in its own repository that doesn't want the ledger in git adds `data/summary-costs.json` to its `.gitignore` (its runs then start each month's log again, from the summary files, which don't record what they cost: the month's row counts only what that run's machine has logged).

Each network run of a town (`pipeline/network.py`'s `run_town`) has a name, from when it started, which its run record gives (`"run"`) and every line its steps write to the cost log has. When the run ends, what its lines add up to is kept with the town's costs, as `runs/<run>.json`: its requests, cost, and token counts, in all and by kind, with when it started and ended (a run that logged no request keeps none). That's `costs/<town>/runs/` in the private store, or `data/costs/runs/` without one. A batch's lines are written when it's collected, so its cost is the collecting run's; a run apart from `run_town` (the recordings, `pipeline.fetch_recordings`) has no name, so its lines count in the month's row and in no run's record. Reading what each town's runs cost needs the private store's keys, so whatever shows it can't be a public page. The run record committed with the town's data (`data/run.json`) has the run's seconds from start to end (`"seconds"`) and each step's, and no cost, token, or request count: with the models' published prices, those would give its cost.

The first run with the private store's keys moves a town's existing `data/summary-costs.json` into the store (the network's budget step imports every town's before any town runs), starts the month's log from it, and deletes the file, so the run's data commit takes it out of git. Its earlier versions stay in the git history.

The network's monthly budget is given as the secrets `SUMMARY_BUDGET` (dollars a month) and `SUMMARY_BUDGET_MONTH` (`YYYY-MM=dollars` for a month with its own, several separated by commas), so the run logs never show it: GitHub hides a secret's value in a log. `python -m pipeline.network budget` prints each town's share for the run as a fraction of the month's budget, and the budget's use as a fraction; the summaries step makes the fraction dollars again from the same secrets. No step prints what anything cost. The minutes and translation sets (`pipeline/evaluate.py`) leave the costs out of their reports and JSON when `PUBLICK_HIDE_COSTS` is set, as a workflow whose log is public sets it.

One-time setup, with Cloudflare R2:

1. **Create a bucket** (**R2 object storage → Create bucket**), separate from the documents and sites buckets. Give it no custom domain and leave its `r2.dev` address off, and bind it to no Worker: nothing should serve it.
2. **Create an API token** (**R2 object storage → API Tokens → Manage → Create Account API token**) with *Object Read & Write* on that bucket only.
3. **Set the secrets** `PRIVATE_ENDPOINT` (`https://<account id>.r2.cloudflarestorage.com`), `PRIVATE_BUCKET`, and the token's `PRIVATE_ACCESS_KEY_ID` and `PRIVATE_SECRET_ACCESS_KEY`; on Amazon S3, the endpoint is the region's (`https://s3.<region>.amazonaws.com`) and the repository variable (not a secret) `PRIVATE_REGION` is set to that region too (R2 needs none: it takes `auto`, the default); for a network, `SUMMARY_BUDGET` (and `SUMMARY_BUDGET_MONTH` when a month has its own).
