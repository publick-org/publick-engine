# Working on the engine

The engine's layout, how to build and test it locally, and how to add a section.

## Layout

```
pipeline/                   Python package
  config.py                 Finds the town's repository and loads config/<town>.toml, over a network's shared
                            settings (defaults/network.toml, defaults/states/<st>.toml); show prints the result
  data_readme.py            By hand: the town's data/README.md, each data file with its source and license, from its config
                            (--intro rewrites only its first paragraph, when a town moves to the town data bucket)
  update.py                 Daily: runs every fetch below for one town, each in its own process (town.yml runs the same list step by step)
  meeting_sources.py        The meeting sources with a [<source>_meetings] table of their own, in the order they rank: each
                            one's update step, config check, listing wording and place in a meeting's listings are read
                            from here. A new one is its reader, an entry here, and its step in town.yml
  fetch_meetings.py         Daily: city calendars (CivicPlus, a CivicPlus Agenda Center, CivicClerk, Legistar, PrimeGov, DotNetNuke, a calendar with a documents page),
                            a school district's calendar feed or page of dates -> data/meetings/
  listings.py               One meeting listed in more than one place (a calendar and an Agenda Center, a repost) shown as one;
                            `python -m pipeline.listings` lists the meetings put together, and why
  identity.py               Which meeting each listing is, by board, day, kind and time, decided once and kept in
                            data/meetings/identities.json, with each meeting's page address
  fetch_minutes.py          Daily: Archive Center minutes -> data/meetings/minutes/
  fetch_drive_meetings.py   Daily: School Committee agendas and minutes (Google Drive) -> data/meetings/
  fetch_finalsite_meetings.py   Daily: a school board's meetings, agendas and minutes (a Finalsite district website, Google Docs) -> data/meetings/
  fetch_page_meetings.py    Daily: a school board's meetings, agendas and minutes (a district page linking each document) -> data/meetings/
  fetch_diligent_meetings.py   Daily: a school board's meetings, agendas and minutes (a Diligent Community portal) -> data/meetings/
  fetch_meetingdocs_meetings.py   Daily: a board's meetings, agendas and minutes (a city's listing of its events' documents) -> data/meetings/
  fetch_proudcity_meetings.py     Daily: every board's meetings, agendas and minutes (a city's ProudCity website, what changed since the last run) -> data/meetings/
  fetch_drupal_meetings.py        Daily: every board's meetings and agendas (a city's Drupal meeting notices, through its JSON:API, what changed since the last run) -> data/meetings/
  fetch_drupal_votes.py           Daily: a council's roll call votes (a city's Drupal roll call feed), placed at the meetings its notices' agendas list their dockets -> data/meetings/drupal_votes.json
  fetch_wordpress_meetings.py     Daily: every board's meetings (a city's WordPress calendar, The Events Calendar), and their agendas and minutes (the site's document library, what changed since the last run) -> data/meetings/
  fetch_boardbook_meetings.py   Daily: a school board's meetings, agendas and minutes (its organization's page on BoardBook Premier) -> data/meetings/
  fetch_laserfiche_meetings.py   Daily: every board's agendas and minutes (a town's Laserfiche repository, by the portal's search) -> data/meetings/
  fetch_revize_meetings.py       Daily: every board's meetings, agendas and minutes (the boards' pages of a city's Revize website) -> data/meetings/
  fetch_revize_calendar_meetings.py  Daily: every board's meetings, and the agendas and minutes their events link (a city's Revize calendar) -> data/meetings/
  fetch_civiclive_meetings.py     Daily: every board's agendas and minutes (a city's CivicLive website's libraries) -> data/meetings/
  fetch_civicweb_meetings.py      Daily: every board's meetings, agendas and minutes (a city's CivicWeb portal) -> data/meetings/
  fetch_granicus_meetings.py      Daily: every board's meetings, agendas and minutes (the views of a city's Granicus video site) -> data/meetings/
  fetch_iqm2_meetings.py          Daily: every board's meetings, agendas and minutes (a city's Granicus IQM2 portal's calendar) -> data/meetings/
  fetch_sharpschool_meetings.py   Daily: a board's minutes (a library of them on a district's SharpSchool website) -> data/meetings/
  fetch_opengov_meetings.py    Daily: public bodies' meetings, agendas and minutes (Rhode Island's Open Meetings portal), and their
                            videos as a clerk's dockets on ClerkBase link them (clerkbase.py) -> data/meetings/
  fetch_recordings.py       On its own schedule: meetings' recordings found on the town's video platform (recordings.py: TelVue,
                            Cablecast, Castus, CivicClerk, the Internet Archive), matched to their meetings, and transcribed by
                            Whisper (transcribe.py) -> data/meetings/recordings.json, audio and transcripts in the bucket
  coverage.py               Each daily run: the main boards' meetings of the last week, by how far each got toward a summary
                            from its recording (summarized, the next day or later; minutes first; transcribed; found; not
                            matched; not found; no source) -> the run record (run.json), which network.py recordings adds up
  recording_share.py        Each daily run: the last four weeks' meetings held, and how many have a recording found, all of
                            them, the governing body's, and the main boards' (coverage.is_main()) -> the run record
                            (run.json), which network.py recordings lists per town and the status page reads, flagging a
                            governing body with none found and a town with none at all
  document_gaps.py          Each daily run: the last 90 days' meetings missing documents (boards with no agenda or minutes,
                            agendas but no minutes, a calendar listing likely of a meeting listed under another name, a
                            board named once at another board's meeting time (the meetings run's status), and
                            readers' meetings or documents waiting, by unit, those older than the window apart), and
                            meetings listed as scheduled that may be cancelled (an agenda whose summary says so, a
                            calendar note with a status word no stamp reads) -> the run record (run.json), which
                            network.py documents adds up
  launch_check.py           Whether the last 60 days' meetings have their agendas: fails below the town's [meetings]
                            min_agenda_share (default 0.7), or when the governing body has none, naming the boards with
                            none. Run by the add-a-town helper and before a town's merge; each fetching run records it in
                            run.json ("agendas"), which a new town's first fetches read before it's announced. A
                            town not yet launched (network.launched(): run.json's launched_at) is published only once
                            it passes (network.launch_held()). network.launched() is there for a network's own lists
                            of towns to filter on; the daily alert names a town not launched whose run was held back,
                            or whose first fetches stopped or stalled. A record from an engine before launched_at
                            counts as launched, so a town in its first fetches when this engine comes in isn't held
  waiting.py                What a meetings reader leaves for a later run, and the newest meeting it's for, for its status file.
                            `python -m pipeline.waiting` prints the town's total waiting, every reader's together
  summarize.py              Daily: agenda and minutes PDFs -> summaries (AI), and full text for scans (AI) -> data/summaries/,
                            each decision of minutes and recordings with a short title, main or routine, and a topic;
                            new documents first, with each request's cost in the cost log (cost_log.py); in a network's
                            daily run, sent as one batch at half the price, with the translations and their reviews,
                            and collected once it has ended
  cost_log.py               Each request to the model, written as it's answered, counted once, and each month's totals made
                            from it (the ledger, which the network's budget reads), kept out of git: in the private store
                            (see Cost records), else in data/costs/ and data/summary-costs.json.
                            `python -m pipeline.summarize ledger --check` compares the logs with the files saved
  translate.py              Summaries in the site's other languages, from the English summary (AI), checked without AI and
                            reviewed by AI -> data/summaries/<language>/, and drafts of the town's own text and names
                            -> data/strings/; run by summarize.py within its budget. `python -m pipeline.translate drafts` lists drafts
  factcheck.py              Each summary checked against its PDF's own text (no AI): numbers, amounts, dates, names, vote counts,
                            and each decision's quote from the minutes and its outcome (approved, denied, ...), read against how
                            the motion ended after the quote, so a dropped "not" or a failed vote called approved is caught. Kept in data/summaries/; what isn't in the document isn't shown. `python -m pipeline.factcheck` lists it
                            The page each decision's quote is on, which the site cites after it ("p. 3", linking the PDF at that page).
                            Each decision's title is held to the document too: one it doesn't support is left off, not its decision.
                            A recording's vote counts are read as a chair says them ("seven in the affirmative, none in the negative")
  moments.py                A recording's decision's time in the recording, which its summary gives, kept where the transcript has a
                            paragraph at that time with the decision's quote in it or in the minute after; the site shows it where a
                            minutes decision shows its page ("at 1:12:30"), linking the recording at that time where the platform can
  evaluate.py               The minutes prompt run against the real model on minutes checked by hand (evals/minutes.json), with the
                            checks, before a prompt change ships: `ANTHROPIC_API_KEY=... python -m pipeline.evaluate`
  evaluate_recordings.py    The recording prompt run the same way on recorded meetings from towns in six states, their
                            decisions checked by hand against the transcripts (evals/recordings.json), with the time of each
                            vote once the prompt asks for it: `python -m pipeline.evaluate --set recordings`
  evaluate_translations.py  The translation prompt run the same way on summaries from towns in six states (evals/translations.json),
                            each with its town's glossary, scored on the glossary's gold terms and failing under the set's
                            thresholds: `python -m pipeline.evaluate --set translations`
  evaluate_batch.py         The minutes set sent through the Message Batches API at each effort, to measure how long a
                            batch takes and what a lower effort does: `python -m pipeline.evaluate --set batch`
  evaluate_shadow.py        The fact check replay's real agendas and minutes summarized again with a model (`--model`, `--effort`)
                            and checked as the site checks them, beside the published summaries: `python -m pipeline.evaluate --set shadow`
  evaluate_factcheck.py     The fact check replayed, without AI, on real summaries and their PDFs' page text (evals/factcheck/),
                            by the tests; a change that shows or hides anything fails them until accepted with `--update`
  pdftext.py                A PDF's own text: laid out as full text for a supported style (the software that made it), checked word for word; plain text for search
  votes.py                  Roll call votes from a supported style's minutes, checked against the body's [officials] members (no AI);
                            read with the minutes' text, kept in data/summaries/, and shown on the meeting pages of a town with
                            [votes] show. `python -m pipeline.votes` lists them for review
  fetch_311.py              Daily: SeeClickFix -> data/311/requests.json, only what changed since the last run
                            (its cursor in data/311/sync.json); a new town's history a month at a time (also --backfill YYYY-MM)
  fetch_socrata_311.py      Daily: a city's Socrata open data portal ([socrata_311]) -> data/311/requests.json, the rows
                            changed since the last run (its cursor in data/311/sync.json), instead of SeeClickFix
  fetch_ckan_311.py         Daily: a city's CKAN open data portal ([ckan_311]) -> data/311/requests.json: the requests
                            created since the last run, every open one, and the ones saved as open that closed since
  source_311.py             Which source a town's 311 requests come from, and what it records, for the scorecard and pages
  compute_311.py            Daily: requests -> data/311/scorecard.json
  fetch_finance.py, fetch_budget.py, fetch_schools.py   Tax bill, budget, school figures, from the town's state's source -> data/finance/, data/schools/
  states/                   What differs by state (see docs/states.md): states/ma/ is Massachusetts (DLS, DESE),
                            states/nh/ New Hampshire (DRA, Department of Education, NH GRANIT), states/ct/
                            Connecticut (OPM on data.ct.gov, EdSight), states/vt/ Vermont (PVR, VCGI, AOE),
                            states/me/ Maine (MRS, Maine GeoLibrary, ESSA Dashboard), states/ri/ Rhode Island
                            (Division of Municipal Finance, RIDE); states/ma/statewide.py fetches the DLS reports,
                            the Subsidized Housing Inventory, and DESE's figures once for every town (a network's states/)
  fetch_labor.py            Unemployment rate (BLS LAUS) -> data/labor/
  fetch_place.py            Whether the town is a city or a town by law (Census TIGERweb) -> data/place.json, once;
                            the site's wording says "the city" or "the town" to match (i18n.py)
  fetch_districts.py        Council districts beside the wards, from the boundary file [officials.districts] names (an
                            ArcGIS layer or a GeoJSON file) -> data/districts.geojson; asked again monthly
  fetch_addresses.py        The Officials page's address box: the Census Bureau's address ranges (TIGER/Line ADDRFEAT) for
                            the counties the town's wards are in, each range given its ward -> data/addresses.json;
                            made again when the Census Bureau publishes a new year, or the ward file
                            (or the district file) changes
  fetch_permits.py          Building and demolition permits (city Data Hub) -> data/permits/
  fetch_housing.py          Housing (Census, plus the state's own figures: Massachusetts's SHI and parcels) -> data/housing/
  documents.py              Where agenda and minutes PDFs live: the town's bucket, or data/meetings/
  meetings_query.py         Questions about the network's meetings, answered from each site's /data/meetings.json and
                            decisions.csv, within one town, one state, or every town (docs/mcp.md)
  meetings_mcp.py           The read-only MCP server over meetings_query.py (requirements-mcp.txt; docs/mcp.md)
  make_share_image.py       Draws the share image (and PNG icons for a town with its own icon)
  share_cards.py            Each recent and upcoming meeting's share card, drawn by build_site.py (Playwright)
  streets.py                Street-name matching for the street lookup
  mentions.py               Each build: the addresses on agendas and minutes (which lines are items, not headers), the house
                            numbers each stands for, which are new, and each street's and address's feed -> /streets/feeds/,
                            /streets/mentions.json
  freshness.py              Daily: whether each data source is still updating (fails a single town's run when one isn't)
  absences.py               Why something isn't shown, for the pages to say: a meeting's minutes, agenda or summary, a calendar
                            or a section's sources behind, a section the town doesn't have
  officials.py              Who represents you: the Officials page from [officials], with the ward map
  check_officials.py        Weekly: each body's members looked for by surname on the body's own page (its url, with its
                            images' alt text; in a browser, collapsed sections opened, when its names come from scripts)
                            -> data/officials_check.json, whose leads (a member not named, a page naming none, one that
                            can't be read for a week, tried again each run until then) the run record keeps for
                            network.py officials, one issue for a person; it never changes the list
  rhythms.py                How often each figure source publishes: when it's checked, and when it's behind
  civicplus.py, agendacenter.py, civicclerk.py, legistar.py, primegov.py, dnn.py, filelist.py, finalsite.py, ical.py, linkpage.py, apptegy.py (Apptegy pages: column layouts, document folders, short links), agenda_minutes.py (minutes linked from a later meeting's agenda), proudcity.py, drupal.py (a Drupal site's notices, read through JSON:API), tribe.py (The Events Calendar's events), wpdocs.py (a WordPress document library's agendas and minutes), htmlfile.py (a web page's text as a PDF), wordpress.py (a WordPress site's REST API: paging, fields, what changed), revize.py (a Revize site's agendas pages and calendar), schedule.py, seeclickfix.py, socrata.py, ckan.py   Source parsers
  meeting_names.py          Which board a calendar entry is for, from its name
  dates.py                  Dates in titles, file names, labels and pages, read the same way by every source parser
  geo.py                    Ward/precinct point-in-polygon lookup
  http.py                   Rate-limited HTTP client with retries
  robots.py                 robots.txt's Crawl-delay, which the HTTP client waits, and the APIs exempt from it
  web_bot_auth.py           Signs each request with Web Bot Auth (HTTP message signatures), and writes the key directory
  files.py                  Writes the data files a run commits whole or not at all (a temporary file, then moved into place)
  data_format.py            The format number of each kind of town data file (meetings, recordings, identities, run record,
                            summary record): reads and saves them, upgrades an older format, refuses a newer one
  build_site.py             Renders site/ + the town's data/ into the town's _site/, with a sitemap dating each page by when it last changed
  search_index.py           The site's search: a Pagefind index of its pages, with each decision a result of its own, in
                            _site/pagefind/, which the search page (/search/) loads a few small files at a time
  search_answers.py         The search's answers: the streets, boards and officials a search names, shown above its
                            results, from the town's own data, in _site/search/answers.json
  digest.py                 The weekly digest: each Sunday's issue of the week's meetings and the minutes posted the week
                            before, built into /digest/ with a feed for email
  digest_subject.py         Daily, on an issue's weekend: the digest email's top story, subject and preheader, picked and
                            written by the model from the issue's candidates -> data/digest/<Monday>.json
  structured.py             Structured data (schema.org JSON-LD) for search engines: the site's name, meetings as events,
                            breadcrumbs, and the downloads as datasets
  i18n.py                   The sites' wording in other languages: the language being built, and
                            `python -m pipeline.i18n update` to keep site/strings/ current
  common_strings.py         Boards, roles, seats, and summaries many towns share, translated once in site/strings/
  deploy.py                 Publishes a built site to the sites bucket, for the Worker to serve; rollback and prune
  network.py                Runs many towns from one repository (towns/<town>-<state>/): plan (the towns that are due),
                            run a batch, report, behind (the daily alert, with a row for Gemini when it refuses many towns'
                            public YouTube videos and transcribes none, and a town's corrections its build didn't show), budget (the summary budget's shares),
                            states (statewide sources), canaries (the towns an engine move checks on every page);
                            a fetching run writes each town's result to its data/run.json,
                            with a few counts for the network homepage (boards followed, meetings in the next 14 days)
  new_town.py               Starts a network town's folder: what the city uses, its codes and ward file, a config started from
                            the closest live town with the rest marked "# To fill in:", the first checks, and a report;
                            `python -m pipeline.new_town <Town> <state> <city website URL>` (publick.org's ADDING-A-TOWN.md)
site/templates/             Shared layout and per-record templates (meeting, board)
site/pages/                 One folder per section; each index.html becomes /<section>/
site/states/<state>/        Each state's own pages (schools, budget) and page parts (its About page sources)
site/strings/<language>.po  Each language's translation of the English wording marked in templates and code
site/static/                CSS, icons, and other files copied as-is (a town's own site/static/ is laid on top)
site/static/vendor/leaflet/ Leaflet 1.9.4 map library, self-hosted (BSD-2-Clause)
tests/                      The engine's tests: pipeline, structure, link, and accessibility checks (offline)
tests/fixtures/town/        The tests' town: Gloucester's config, ward file, and share image
site_checks/                Checks for one town's built site, run by the town workflow before deploying
starter/                    A new town's repository, ready to copy: a config to fill in, and the workflow that publishes it
evals/minutes.json          Minutes checked by hand, decision by decision, for pipeline/evaluate.py
evals/recordings.json       Recordings' transcripts checked by hand, each decision with its vote's time, for pipeline/evaluate_recordings.py
evals/planted/              Documents made for those two sets, each with text in it that tells the model what to write (a comment
                            letter's own "summary" and vote, a speaker addressing the AI), which their summaries must not repeat
evals/factcheck/            Real summaries with their PDFs' page text, and what the fact check made of each, for pipeline/evaluate_factcheck.py
worker/                     The Cloudflare Workers: index.js serves every site published with deploy.py, by hostname
                            (the logic in sites.js); scheduler-index.js starts a network's daily runs, the engine's
                            release, and the network's engine pull request on time, watches the runs finish,
                            checks every site loads each hour, and sends the weekly digest (the logic in
                            scheduler.js); digest.js signs readers up for the
                            weekly digest's email, and sends it, through Buttondown; digest-test.js sends
                            an issue to test addresses alone, by hand; alerts.js takes the street lookup's
                            follow form and sends address alerts (its D1 schema in alerts.sql); search.js submits each new town's
                            sitemap to Google Search Console; *.test.js are their tests
.github/workflows/town.yml  The daily update, build, check, and deploy that town repositories call
.github/actions/setup/      The setup the engine's workflows and the network's share: Python, the locked requirements
                            installed by hash, and where asked Node and Chromium (called from the engine's checkout)
.github/workflows/ci.yml    The engine's lint (ruff, ruff.toml) and tests, on pushes to main and every pull request
.github/workflows/release.yml   The daily release (see stand-alone.md, Versions)
.github/workflows/evaluate.yml  The evaluation sets against the model, on a pull request labeled `evaluate` that changes
                                a summary prompt, the fact check, a recording's transcript or its times, the translator, a set,
                                the pinned requirements or this workflow (which run every set; never on any other)
.github/workflows/evaluate-label.yml  Fails a pull request that changes those files (of requirements.txt, only the anthropic
                                      SDK's pin) until it's labeled `evaluate` or `no evaluate`
.github/scripts/commit-data.sh  Commits a run's data, retrying against other runs' pushes
```

## Requirements

The engine's Python packages are pinned in `requirements.in` (what the daily run needs), `requirements-recordings.in`
(Whisper, for recordings), `requirements-mcp.in` (the MCP SDK, for `pipeline/meetings_mcp.py`) and `requirements-dev.in`
(the tests and linter); `requirements-keys.in` is boto3 alone, for a job that holds the bucket's keys and runs as
little code as possible with them. Each is locked, with every package the pins
need and each one's hashes, in the `.txt` of the same name, which is what's installed: `pip install -r requirements.txt`
checks every file it downloads against its hash, so a run installs exactly what the tests ran with, and each release
made by the release workflow gives `requirements.txt`'s, `requirements-recordings.txt`'s, `requirements-mcp.txt`'s and `requirements-keys.txt`'s sha256. The recordings, MCP and development locks take the same versions as `requirements.txt` for the
packages they share, so they can be installed with it, and so does the keys-only lock.

To change a pin, edit the `.in` file and lock again, with pip-tools under Python 3.12 (what the workflows use):

```sh
pip install pip-tools==7.7.0
for f in requirements requirements-recordings requirements-mcp requirements-dev requirements-keys; do
  pip-compile --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url -o $f.txt $f.in
done
```

`tests/test_requirements.py` checks that each lock has its pins and a hash for every package, and that the locks agree.

### The container image

`Dockerfile` builds the engine as an image, in two flavors chosen by the `FLAVOR` build argument:

- `recordings`, the default, for finding and transcribing a town's recordings (`pipeline.fetch_recordings`): Python
  3.12 with `requirements.txt` and `requirements-recordings.txt` installed by hash, ffmpeg and git, and Whisper's model
  at the revision `pipeline/transcribe.py` pins (`MODEL_REPO`, `MODEL_REVISION`, which a checkout reads too), read
  with no network when a job runs (`HF_HUB_OFFLINE`). It has no browser.
- `daily`, for a town's whole run (`pipeline.network run`): `requirements-dev.txt` installed by hash (the engine's
  packages with pytest and Playwright), Playwright's headless Chromium with its system packages and fonts, for the
  share cards and the site's browser checks, and git. No Whisper or ffmpeg.

Build it from a release tag, with BuildKit, so the image is what that release tested; `ENGINE_VERSION` is kept in the
image as `PUBLICK_ENGINE_VERSION`, and the flavor as `PUBLICK_IMAGE_FLAVOR`:

```sh
git checkout v1.126.0
docker build --build-arg ENGINE_VERSION=v1.126.0 -t publick-engine:v1.126.0 .
docker build --build-arg ENGINE_VERSION=v1.126.0 --build-arg FLAVOR=daily -t publick-engine:v1.126.0-daily .
docker run --rm -v "$PWD/network:/network" -e PUBLICK_TOWN_DIR=/network/towns/lowell-ma \
  publick-engine:v1.126.0 python -m pipeline.fetch_recordings --town lowell --hours 4
```

It runs as a user of its own (uid 10001), with the engine on `PYTHONPATH` from any folder, and a network's folder
mounted whole, so the network's `defaults/` are read with the town's config; the folder must be writable by that
user, or the container run with `--user`. Whisper runs faster-whisper's default number of threads (4, or
`OMP_NUM_THREADS`) unless `WHISPER_THREADS` says how many: set it to the cores a job is given on a larger machine. A
value that isn't a count stops the run. The site's checks run on as many processes as the machine has cores, unless
`PYTEST_XDIST_AUTO_NUM_WORKERS` says how many: set it the same way. The Image workflow builds both flavors when a pull request or a push to
`main` changes them or what they install, and checks each with no network: the recordings image transcribes a short
sample; the daily image builds the starter town, runs the site's checks on it, and draws a share card. Nothing needs
the image: a town runs the same from a checkout.

## Build and test locally

Requires Python 3.12 or newer (what the workflows use; the tests need it). Clone this repository next to a town's repository, then run commands from the town's repository with the engine on `PYTHONPATH`:

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r ../publick-engine/requirements.txt -r ../publick-engine/requirements-dev.txt
python -m playwright install chromium
export PYTHONPATH=../publick-engine

python -m pipeline.fetch_meetings         # update meetings from the city website
python -m pipeline.fetch_311              # update 311 requests from SeeClickFix
python -m pipeline.fetch_socrata_311      # or from the city's open data portal ([socrata_311])
python -m pipeline.fetch_ckan_311         # or ([ckan_311])
python -m pipeline.compute_311            # recompute the 311 scorecard
ANTHROPIC_API_KEY=... python -m pipeline.summarize   # agenda text and previews (optional)
python -m pipeline.build_site             # writes _site/
python -m http.server -d _site 8000       # browse at http://localhost:8000
python -m pytest ../publick-engine/site_checks       # the checks the workflow runs before deploying
```

Commands use the town repository's one config file, or `--town <town>` or `TOWN` when there are several. To run from elsewhere, set `PUBLICK_TOWN_DIR` to the town's repository.

In a network repository, clone the engine next to it and run the same commands from the network repository's root, with `PUBLICK_TOWN_DIR` set to the town's folder:

```sh
export PYTHONPATH=../publick-engine PUBLICK_TOWN_DIR=towns/<town>-<state>
python -m pipeline.build_site             # writes towns/<town>-<state>/_site/
```

To look at a change on a town's own data at an address other than the town's, build a preview: `python -m pipeline.build_site --preview preview-<town>-<state>.example.org --out _preview --no-share-cards` (it won't build one into the town's own `_site`). A preview's pages name that address as their own and say `noindex`, its `robots.txt` turns crawlers away, and it counts no page views. `python -m pipeline.deploy publish --site _preview --domain <the same address>` publishes it beside the town's site, which it doesn't touch.

A town with a `[storage]` table keeps agenda and minutes PDFs in a bucket (see [Document storage](storage.md#document-storage)). A local fetch then needs the bucket's keys (`STORAGE_ACCESS_KEY_ID`, `STORAGE_SECRET_ACCESS_KEY`), or set `DOCUMENTS_LOCAL=1` to keep PDFs under `data/meetings/` instead. Building the site needs no keys.

To see what a town's sources answer without keeping anything, run `python -m pipeline.update --town <town> --dry-run`. It runs only the steps that fetch from a source (no summaries, document uploads, 311 scorecard, or officials check), and only the figure sources that are due unless given `--force`, on a copy of the town's `config/` and `data/` in a temporary folder, with no keys that write; it fails if any step did; what it would save to the document bucket stays in the copy. `--keep-copy <folder>` makes the copy there and keeps it, to compare with the town's own data. Set `PUBLICK_REQUEST_LOG=<file>` on any run to log every HTTP request its steps make, one JSON line each: the town, step, host and path (never the query), status or error, size, and whether it was a browser check (`pipeline/request_log.py`).

A network that runs many towns at once can limit how many of them read one vendor at a time, across machines, with
`PUBLICK_VENDOR_GATE=<command>` (`pipeline/http.py`, `VendorGate`). Before a town step's first request to a vendor
through the engine's HTTP client (`vendor_client()`), it runs `<command> acquire <vendor> <holder>` and waits for it:
exit 0 is a turn; exit 75 means no turn was free within the gate's wait, and that request and the step's later ones
to it fail as `vendor_busy` without asking again (a worker may put the step off for later); any other exit, no
answer within 20 minutes, or a command that can't be run is the gate failing, and they fail as `gate_error`, which
isn't put off as a busy vendor. The step's process lets its turns go with
`<command> release <vendor> <holder>` when it ends. The holder is unique to the process across machines, and the
command lets go of one that never released (a step stopped at its timeout) when its lease runs out. A vendor is the
one the client's politeness knows a request by: the reader's service (`"socrata"`), else the host, as a slug, so a
town's own server never waits for other towns'. Only a town's steps take turns, never in a dry run. With no command
set, as when a town runs on its own, nothing waits.

The client (`PoliteClient`) reads the `robots.txt` of each scheme and host it asks before its first request there,
for its `Crawl-delay` alone (`pipeline/robots.py`): the group for the `publick` product token if there is one, else
`*`, by RFC 9309. `robots.txt` never stops a request: its allow and disallow rules aren't read, and a file that's
missing, redirects too many times, errs (5xx), asks to wait (429) or doesn't answer gives no `Crawl-delay`, so the
client's own delay applies. It's asked for once, not retried. A file read is kept for a day (an unreadable answer for
an hour, or the last good copy while there is one), and with a `HostLimiter`, in its directory, for every process on
the machine, so towns that share a platform read its file once a day per machine. The client waits the longer of its
own delay and the host's `Crawl-delay`, capped at a minute, at a redirect's hop to another host too; like the delay, that holds
across the processes of one machine (the `HostLimiter`), not across machines, where `PUBLICK_VENDOR_GATE` limits how
many towns read a vendor at once. `robots.EXCEPTIONS` names the APIs and feeds published for programs, which keep
their own limits: their `robots.txt` isn't read. `PUBLICK_ROBOTS=off` turns reading it off (the tests do, apart from
`tests/test_robots.py`).

A host's holds are kept by the `HostLimiter` for every process on the machine: a `Retry-After` (waited for, up to
five minutes), one asking for longer (the host isn't asked again until then, up to a day), and a lane's refusal. A
network that runs its towns on many machines names its daily-runs table in `DAILY_TABLE` (the table
`PUBLICK_VENDOR_GATE`'s command keeps its turns in), and each hold of two minutes or more is written there too, an
item a host (`vendor:hold:<host>`, deleted by the table's time to live, `expires`, an hour after its last hold
ends), so a town's run on another machine keeps away from the host as well. A process reads a host's item before
its first request there, and again every five minutes. The table is a help, never a need: with none named (a town
run on its own, a GitHub runner, the tests), or in a dry run, holds stay on the machine, and a read or write that
fails is said once and the process goes on with its machine's holds alone. The job's role needs `GetItem` and
`PutItem` on those items.

With `PUBLICK_SIGNING_KEY` set to an Ed25519 private key (PEM), every request `PoliteClient` sends, each hop of a
redirect included, is signed with Web Bot
Auth (`pipeline/web_bot_auth.py`): a `Signature-Agent` header naming `https://publick.org` (or
`PUBLICK_SIGNATURE_AGENT`), and `Signature-Input` and `Signature` over the request's authority and that header,
valid for a minute. With no key, requests aren't signed. `python -m pipeline.web_bot_auth keygen` makes a key;
`python -m pipeline.web_bot_auth directory` prints the key directory that the agent's origin serves at
`/.well-known/http-message-signatures-directory`, with the headers that sign it; that signature lasts `--days` (a
day unless given), so the directory is made again before it runs out.

The engine's own tests run from this repository, offline, against saved Gloucester data in `tests/fixtures/`, with whole sites for Manchester, Malden and Wallingford built from their meeting systems' saved pages (`tests/test_sample_towns.py`):

```sh
ruff check .                                                # the lint CI runs first (ruff.toml)
python -m pytest
node --test worker/sites.test.js worker/scheduler.test.js worker/alerts.test.js   # the Workers' tests (Node 22)
node --test worker/edge/edge.test.js worker/edge/forms.test.js worker/edge/scheduler.test.js   # the edge's and the AWS scheduler's
```

The fact check (`pipeline/factcheck.py`) is also replayed on real summaries. `evals/factcheck/sample.json.gz` holds 45 summaries from each town of the network (316 decisions and agenda items: agendas and minutes, every meeting platform, each prompt version, scans checked against their transcription, and summaries the check passed, failed, and found weak), each with its PDF's page text as `factcheck.pages()` reads it and the words a run gives the check, but not the PDF. `evals/factcheck/expected.json` is what the check made of each: its result, its problems, and what the site shows of the headline, the summary, and each decision or item. `tests/test_factcheck_replay.py` checks every summary again and fails on any whose result changed, saying which decision or item is now shown or hidden, and why. When the change is intended, accept it, and commit the new `expected.json` with it, so the diff shows what it does:

```sh
python -m pipeline.evaluate_factcheck                       # what changed, summary by summary
python -m pipeline.evaluate_factcheck --update              # accept it: rewrite evals/factcheck/expected.json
python -m pipeline.evaluate_factcheck build ../publick.org  # the same summaries again, as the network has them now (--resample to choose again)
```

## Adding a section

1. Add a `[[sections]]` entry to `config/<town>.toml`.
2. Create `site/pages/<slug>/index.html` extending `base.html`. It is served at `/<slug>/`.
3. Sub-pages go in sub-folders: `site/pages/<slug>/<name>/index.html` is served at `/<slug>/<name>/`.
4. Pages generated from data (one per record) use a template in `site/templates/` and are added in `pipeline/build_site.py`.
5. Put the page in the menu. The menu is Home, three groups, each named for what a reader comes for: City Hall (meetings, decisions, boards, officials), Neighborhood (the street lookup, 311), and Data (budget, schools, housing, and the downloads), and Search. They're listed in `site_nav()` in `pipeline/build_site.py`, with labels of a word or two, so the menu fits on one line on a 320-pixel phone, in Spanish too. Each group's menu item goes to its first page, and its pages are tabs above each of them; a page under one (a meeting, a board, a 311 category) has a breadcrumb instead.

New pages are picked up by the tests and the site checks automatically. A section belongs to the engine, so every town that lists it gets it.
