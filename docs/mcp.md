# The meetings MCP server

`pipeline/meetings_mcp.py` is a read-only [MCP](https://modelcontextprotocol.io) server over the
meetings the towns' sites publish. An AI assistant connected to it can answer questions such as "what's
on Gloucester's agendas this week", "what has the Planning Board decided about short-term rentals", or
"which towns in Massachusetts voted on a PFAS settlement", with links to the meetings' pages and the
towns' own documents.

It reads only what each site already publishes ([Open data](site.md#open-data)):
`/data/meetings.json` and `/meetings/data/decisions.csv`; for two tools, the town's document archive
on its files host (below); and for one, the states' public coverage files there. It makes no model calls and keeps nothing
about the questions it is asked. The towns come from the network's sitemap index
(`https://publick.org/sitemap.xml`), so a town is covered from its first build.

## Tools

| Tool | Answers |
|---|---|
| `list_towns(state?, offset?, limit?)` | The towns covered, each with its site, a page at a time |
| `upcoming_meetings(town, days?)` | A town's meetings from today through the next 14 days (up to 90): board, time, place, remote link, agenda |
| `search_meetings(town, text?, board?, date_from?, date_to?)` | A town's meetings, newest first, by words in the summaries and decisions (the agenda's, the minutes' and the recording's), board, and dates |
| `get_meeting(town, meeting)` | One meeting whole: agenda and minutes, each with the town's document, the saved copy, and its summary and decisions; its recording, with its length, machine transcript, and summary, whose decisions each have their moment in it; and every recording of the meeting |
| `search_decisions(text, town?, state?, kind?, date_from?, date_to?)` | Decisions containing the words, in one town, one state, or every town; `towns_searched` counts the towns whose decisions were read |
| `search_documents(town?, text?, board?, kind?, date_from?, date_to?, sort?, state?)` | The full text of a town's documents (every agenda and minutes Publick holds for it, and its recordings' machine transcripts), or by words of every Publick town's in a state at once, best match first or newest first, by words or "a phrase" in their text (OR between alternatives), board, kind and dates, with a snippet marking the words |
| `get_document_text(town, document, offset?, max_chars?, find?)` | One document's full text, as read from the PDF or a recording's machine transcript, or only the passages around some words (`find`), with the town's address for it and Publick's copy |
| `archive_coverage(state?, town?, status?, offset?, limit?)` | What the archive holds for each municipality in a state, and what it can't hold and why: the state's counts and its municipalities a page at a time, or one municipality's sources and boards |
| `list_changes(since, town?, state?, limit?)` | What changed in a town's records, or a state's towns', after a moment: meetings listed or changed, documents posted, summaries written, and documents added to the archive, oldest first, a page at a time |

Every tool is marked read-only, and carries its title in its annotations too (`annotations.title`), where a
directory listing reads it. Each answer carries the meeting's page, the town's document (the
record) and Publick's saved copy; each summary is labeled as written by a language model, and the
server's instructions say the town's document is the official record. A meeting the town has taken off its
own listing (the export's `listed: false`, which its page flags) is marked `removed_from_town_listing`.

A meeting's `status` in `upcoming_meetings`, `search_meetings` and `get_meeting` is the export's, except
that a `scheduled` meeting on or before the town's today becomes:

- `held` where the record shows it took place: its minutes (saved, or linked by the town where no copy is
  saved) or a recording of it (transcribed, or matched to it with a length). A saved file the summary found
  isn't minutes (`is_minutes: false`, such as a notice filed as minutes), a matched stream with no length
  (one yet to run, or that never ran), and an agenda, posted before the meeting, don't count.
- `past` once its day has ended with neither posted yet. Minutes are often posted weeks later, so `past`
  doesn't say the meeting wasn't held.

A meeting today with nothing posted stays `scheduled` until the day ends. The town's today is the date
where it is, taken from the UTC offset of its export's `built_at`. The export's other statuses
(`cancelled`, `postponed`, `rescheduled`) are given as they are. The export itself keeps its own
`status`: the open-data format doesn't change.

The instructions open with what the server covers: one town by name, or Publick's towns with their states,
taken from the network's town list when the server is built (so a new state is named from its first town),
and that it covers those towns only, not every town in those states. `list_towns` says whether a town is
covered, and a search by state covers only Publick's towns there. They name no other tool or service.

A meeting in a list (`upcoming_meetings`, `search_meetings`) always has `agenda` and `minutes`: null
means the town hasn't posted that document yet. One the town links where no copy is saved (minutes on a
records portal that answers a download with a browser check, or one not saved yet) has its `record` and no
`saved_copy` or `headline`, from the export's `agenda_url` and `minutes_url`, and a `note` that says so;
`get_meeting` gives it the same way. The document archive (`search_documents`) may hold a copy of it. It has `recording` too: null when there's none, the
recording's address alone when it isn't transcribed, and `recordings` (each one's address, title, length in seconds and part) when the meeting has any.

`search_meetings` without `date_to` (and without a `date_from` of the town's today or later) leaves out
the meetings after today that have nothing posted yet, cancelled ones too, so a search starting from a past
date isn't led by the calendar's empty future dates, and counts them in `later_scheduled` with a note. A
meeting after today with its agenda posted is kept. `date_to`, or `upcoming_meetings`, gives the rest.

A search by words (`text`) gives each meeting `matched`: the fields that hold every word, or, where no one
field does, those that hold any. A field is `board`, `title`, or a document's `headline`, `summary`,
`decisions` or `items`, as `minutes.summary`. So a meeting whose headline doesn't show why it was found
says where to read.

A meeting's recording, in `get_meeting`, is the one transcribed: its address, its length (`seconds`,
all its parts together, null when a part's length isn't known), the machine transcript saved on the site, and a language model's summary of the transcript, labeled as
such, with the decisions heard in it. Each decision has its `moment` where the summary kept its time and
the transcript confirms it, where the meeting's page links it: the time in the recording (`at`, as
`1:02:03`), the part for a meeting recorded in parts, and the recording's address at that time (`url`,
null on a platform whose links can't start at a time). Until the minutes are summarized, those are the
meeting's decisions. `recordings` lists every recording matched to the meeting, as its page does.

The server's instructions send a question about what was decided to `search_decisions` first: it reads
the decisions in `decisions.csv` (from the minutes, or the agenda or recording until the minutes are
summarized), where `search_meetings` reads the summaries and `search_documents` the documents' full text, and
either can miss a decision that `search_decisions` finds. They suggest one town or one state at a time
(a search of a state's decisions is below, under "A search by state"). Each decision carries the `document` it was
read from (`decisions.csv`'s `document_sha256`: the minutes', or the recording's transcript file's), for
`get_document_text`, which finds it where the town's archive lists it with its text (a meeting from the archive's
`since` on, once a run has read it); a recording in parts, and a town whose `decisions.csv` was written before the
column, give none. A recording's `document` in `search_meetings` and `get_meeting` is the same transcript file's
(the export's `transcript_sha256`), not the summary's `sha256`, which differs for a recording matched to another
meeting since it was transcribed.

They also say what the record doesn't hold: nothing from other sources, a recent meeting whose minutes
aren't posted yet, little on why something matters or who supports it. They name no tools but the
server's own.

A question that can't be answered as asked is an error that says what to change, not an empty answer:
a `state` with no towns (naming the states covered), a `kind` that isn't one of the tool's (for
`search_decisions`, `decided`, `recommended` or `procedural`; for `search_documents`, `agenda`,
`minutes` or `transcript`), a `sort` that isn't `newest` or `best match`, or a `date_from` after `date_to`.

Each agenda, minutes and recording that `search_meetings` and `get_meeting` give carries its `document`
(its sha256), for `get_document_text`, and a summary's note says to quote and cite the document, which
`get_document_text` gives whole. The server's instructions say the same: summaries and decisions are an
index; the record is the town's document, to be read before a figure, a date, a name or a vote is quoted.

With `find`, `get_document_text` gives only the passages around those words (`pipeline/document_passages.py`), in
place of `text`: `passages`, in the document's order, each with its `offset` in the text, its `text` exactly as it
stands there, and which of the `words` it holds. The words are read and matched as `search_documents` matches them
(quoted phrases, OR, the start of a word, by stem), but any one of them is enough for a passage. A passage takes in
900 characters on each side of a match, and those that meet are joined. Together they come to at most `max_chars`,
15,000 if left out (a small `max_chars` gives fewer characters on each side); where there are more, those with the most of the words are given, a rarer word counting for
more, and `left_out` gives how many other places have them and where (the first 50). `not_found` lists the words
that aren't in the text. `offset` starts the looking there. Without `find`, the text comes a part at a time.

## The staff memo prompt

The server offers three prompts. The first, `staff_memo`, has three arguments: `town`, as its site names it
(`gloucester-ma`) or by its name and state (`Gloucester, MA`), at most 64 characters and, on a state's server,
in that state; `matter`, the matter pending before the town's board as its agenda names it; and `web`, optional,
`yes` to use web sources as well as the record (below). A town's own
server writes for its own town: `town` may be left out there, and another town is refused. `prompts/get` gives the
method for a staff memo, the research memo a council's staff write for its members before a hearing, to
run in the reader's own client with these tools:

- what is proposed and where it stands, and the town's own history on it, from the town's record, with the
  matter's own documents read to the end;
- what other towns did on the same question, found by searching the state's towns (`search_decisions` and
  `search_documents` with `state`), not from a list of neighbours: every town that took a step (a vote, a
  filing, a hearing, or a decision to drop it), counted; up to about eight of them each get an entry with its
  status in the record's words, what happened after, why, and what that shows for this town, and the rest are
  named in a sentence for each outcome; where a search of the whole state is refused as too large, the memo
  says so and names the towns it searched instead;
- the legal angle as the record gives it;
- before a claim that the record shows nothing, a search of the whole state for it, every result gone
  through and each that could answer it opened (a decision `search_decisions` lists, by its document), and
  the claim worded as "a search of Publick found no …" only if none does;
- the memo's layout: a short plain title; a note that a model wrote the memo from the public record, that it
  can miss facts, and that the towns' documents are the record; a lead of at most three sentences that opens with
  where the matter stands; then background, what other towns did, the legal angle, issues for the board as
  plain questions, next steps with their dates, and sources and limits, where research notes go; at most
  1,500 words (1,000 on a town's own server, which has no other towns to cover), dates written as a reader
  does (Dec. 8), and a link to the town's document for every claim (Publick's copy where the town's has none).

With `web` left out or `no`, the method uses these tools alone. With `web: yes` (also `y`, `true`, `on`, `1`), it
asks the client to start with these tools, then search the web with its own web search tool for what the record
doesn't hold or doesn't hold yet: what happened at a recent meeting whose minutes aren't posted, news coverage and
who supports or opposes the matter, state law and court rulings, and towns Publick doesn't cover. The client opens
a page before stating a fact from it, gives both where the web and the record differ, searches the web too before
a claim that nothing was found ("a search of Publick and the web found no …"), cites a web fact as a link named by
its publisher and date, and cites the town's document wherever it has the fact. The banner says the memo was
written from the towns' public records in Publick and web sources. A client with no web search tool is asked to
say so and write from the record. The server itself fetches nothing from the web, and its instructions don't ask
for web use: only a reader's `web: yes` does.

A town's own server can't search other towns, so its prompt says to say so and points to
`https://publick.org/mcp`. A `matter` longer than 2,000 characters, a town it doesn't take, or a `web` that isn't
yes or no is refused as invalid params, with the reason. The server's instructions end
with the same method in a few sentences, for clients that don't show a server's prompts. The prompt's
name is logged with its request (a name that isn't one, as `(other)`), never its arguments; a `prompts/get`
that fails is logged by the SDK with the type of the error that failed alone, since the error's text can quote
what the client sent.

## The board prep prompt

The second prompt, `board_prep`, gives the method for a briefing a board's members read before a meeting,
item by item through its agenda. Its arguments: `town`, as `staff_memo` takes it; `board`, the board's name as
the town's agenda gives it, at most 100 characters; and `meeting`, its date (`YYYY-MM-DD`), id or page address,
at most 200 characters, or left out for the board's next meeting with an agenda posted (`upcoming_meetings`,
90 days ahead); and `web`, as `staff_memo` takes it. The briefing:

- finds the meeting by the board's main word (the town may list it under a longer or shorter name), and reads
  its agenda to the end, and its packet where the town posted one;
- for each item that asks the board to act, the town's own history on it, searched by what names it (the
  address, the applicant, the project's or the rule's name, its number), with no date limit: earlier hearings
  of the same item, the board's earlier decisions on the same property or question, and other boards' steps;
- for an item that sets a rule or a policy (not one about one property, applicant or violation), what other
  towns' boards decided on the same question, found by searching the state's towns, with the same handling
  as `staff_memo` of a search refused as too large;
- before a claim that the record shows nothing, the same search and reading as `staff_memo`, in the town for a
  point about the town and across the state for one about other towns;
- the layout: a title with the board and the date, the same note that a model wrote it, a lead of at most
  three sentences, an entry for each item that asks the board to act in agenda order (what is asked, its
  history, other towns where they bear on it, and one to three questions a member could ask), the rest of the
  agenda in one sentence, and sources and limits; at most 2,000 words.

The prompts take the same rules on using only these tools, a step's status, citations and the search before a
silence claim, from the same text (`TOOLS_ONLY`, `STATUS_RULE`, `CITE_RULE`, `SILENCE_RULE`), and the same `web`
argument and rules for web sources in place of `TOOLS_ONLY` (`web_parts()`: `WEB_SOURCES`, `WEB_SILENCE`,
`WEB_CITE`). Every prompt the server offers takes `web`; a test lists the prompts and fails on one without it. A
town's own server's briefing says it can't search other towns and points to `https://publick.org/mcp`. A board,
meeting or `web` it doesn't take is refused as invalid params, with the reason, and the prompt is logged as
`staff_memo` is.

## The follow matter prompt

The third prompt, `follow_matter`, gives the method for a short report of what is new in a town's record on one
matter someone follows, by hand or on a schedule. Its arguments: `town`, as `staff_memo` takes it; `matter`, what
to follow as the town's documents name it (an address, a project's name, a bylaw's article), at most 300
characters; `since`, a date (`YYYY-MM-DD`) or a time with its offset from UTC, as `list_changes` takes it, or
left out for the last 7 days; and `web`, as the other prompts take it. A moment later than now is refused. The
report:

- finds the names the matter goes by in the newest document that names it (an address written two ways, a
  project by its applicant, a bylaw by its article), and searches by each;
- reads `list_changes` for the town from the moment, page by page, so that a document posted after the moment
  counts as new whatever its meeting's date, and says where a feed is whole only from a later moment or can't be
  read;
- keeps a result only once its text is read and it is about this matter, not another on the same street;
- gives the next date the matter is before a board, from a new agenda or as the newest minutes state it;
- before a claim that there is nothing new, the same search and reading as the other prompts, in the town, with no
  date limit, so that the report can give the last step the record shows;
- the layout: a title with the matter and the moment, the same note that a model wrote it, a lead of one or two
  sentences, the new steps oldest first, the next date, sources and limits, and the moment to start the next
  report from (the last change's `at`, as `next_since` is null on the last page); at most 600 words.

It searches the town's own record only, on every server. With `web` yes it also searches the web by the matter's
names for what was published since the moment (`FOLLOW_MATTER_WEB`), and gives each page that adds something as a
step of its own, with its date and publisher. A matter, moment, town or `web` it doesn't take is refused as invalid
params, with the reason, and the prompt is logged as `staff_memo` is.

## The search file

A word search (`search_documents` with `text`) reads the town's search file where it has one
(`pipeline/document_search.py`): `archive/search/fulltext.sqlite.gz`, which the archive run builds each
night from every document the archive lists with text ([storage](storage.md#the-document-archive)), with
`archive/search/fulltext.json` beside it giving its format, version and digest. The server fetches the file
once a digest, unpacks it into a folder (`SEARCH_CACHE`, the function's `/tmp` on Lambda) and keeps it there
until the folder passes `SEARCH_CACHE_BYTES` (400 MB if unset), the least recently used town's file going
first. A search there matches every word of three letters or more as the start of a word (porter-stemmed:
"rental" finds "rentals"), a shorter one whole ("a" doesn't match every word starting with "a"), and each
"quoted phrase" as it stands, in SQLite's FTS5. `OR` in capitals between words gives alternatives, at most
eight (`MAX_ALTERNATIVES`; a search with more is refused): `"data center" OR moratorium` finds a document with either, and
`zoning appeal OR zoning variance` one with both words of either side; `or` in lower case, or inside quotes, is a
word. A search by words lists best match first (bm25), or newest first with `sort: "newest"`; and gives each
match's snippet with the words marked «like this». A snippet is cut from the text in Python, where the most of
the words are found together; a text where a word (of every alternative) is found only by its stem is snippeted
by FTS5 in an index of that page's texts alone. (Without a search file, below, every
word is matched as the start of a word.) A search that runs past 15 seconds
(`SEARCH_SECONDS`) is stopped, and the town is searched as below without its file. An answer
from it has `full_text.searched` true and `as_of`, when the file was built; `not_yet_searchable` counts the
documents the town's export has saved since then. At most 5,000 matches are counted.

A town with no search file yet, a file in another format, one that can't be fetched, a search of its file that
ran past its time, or a Python whose SQLite lacks FTS5 is searched as before, one text at a time from the
archive (below), with `full_text.searched` false and why. CI checks FTS5, with the files' tokenizer, in the Lambda runtime's own image.

## A search by state

`search_documents` with a `state` and no `town` searches the documents of every Publick town in the state at
once, by words (`text` is required). It invokes the state search function (`pipeline/state_search_lambda.py`
`search`), named by `STATE_SEARCH_FUNCTION`, which searches the state's search files (`pipeline/state_query.py`,
a base and a delta built nightly from the towns' own), for at most `STATE_FUNCTION_SECONDS` (10). The function is
asked for the towns `list_towns` gives in the state (an archive-only town only with `PUBLICK_MCP_ARCHIVE_ONLY`
on), so its page and count are theirs alone; a state with more towns than one search names
(`state_search_lambda.MAX_TOWNS`, 5,000) is searched town by town. It ranks and pages as a town's search file does: best match or newest first, the first `limit`, and
`count` to 5,000. Each document carries its `town`, and the town-level fields but the meeting's page and
Publick's copy, which `get_meeting` and `get_document_text` give. Its words are matched as a town's search file
matches them (a word of one or two letters whole).

The answer also gives `by_town`: each town with a matching document, most matches first, with how many of its
documents match (every one, not capped as `count` is), the newest and oldest dates, and its best match (by bm25,
the delta's scored as the base would score them), with the fields a document has but its snippet. At most
`BY_TOWN_LIMIT` (50) towns are given (the server asks the function for that many, `town_limit`); `towns_matched`
counts them all. A town not in it has no matching document in the state's files, within the board, kind and dates
asked for. The function counts the towns and their dates in one grouped pass over the matches, after the page and
its snippets, and reads bm25 only for the rows of the towns it gives; where there's no time left for it, or the
function is from a release before it, the answer has no `by_town`.

A function from a release before `OR` reads it as a word, so it doesn't say `alternatives` in its answer; a
search with `OR` that it answers is searched town by town instead (below).

Where the function isn't set (the variable unset, as for a server run by hand), answers with an error, fails,
or doesn't answer within 15 seconds (`STATE_SEARCH_SECONDS`), the state is searched town by town instead, and
only in part: at most `STATE_FALLBACK_TOWNS` (8) towns, the largest first where the state's coverage file gives
their populations (waited for 3 seconds at most), four at a time, each by its own search file (a town with none
isn't searched), for at most `STATE_FALLBACK_SECONDS` (20), and within `STATE_TOTAL_SECONDS` (38) of the
question, inside the hosted server's deadline. That answer is newest first, has no `by_town`, has `full_text.searched` false and
why, and `partial`: the towns searched, how many weren't, and that only part of the state was searched. Where
no town could be searched, it's an error that says so.

`search_decisions` with no `town` searches each state's decisions the same way, through the same function, with
`decisions` (the words) in its event in place of `query`. The state's search files hold each town's `decisions.csv`,
read nightly from its site (below), and the function matches words as a town's own file is matched: every word of
an alternative, each as the start of a word, in the decision or the board's name. It gives the first `limit`
decisions, newest first, how many match in all, every town with a match (its count, newest and oldest dates), and
the towns asked for that the files hold no decisions for. Those towns (a site new since the night's files) are read
from their own sites, as is every town of a state the function can't answer for: not set, an error, a release
before decisions (which reads the event as a search of no words and answers without `decisions`), or files built
without decisions (no `decisions` in their meta). Where a state's function can't answer, reading its towns still
refuses more than `MAX_TOWNS_PER_SEARCH` (100) at once, with why the state's files couldn't be used; where it
answered but more than 100 towns aren't in its files yet, they're named under `not_in_state_file`, not read. The
function's wait and those reads together end within `DECISIONS_TOTAL_SECONDS` (38): the towns are read eight at a
time, and those not read in time are named under `not_searched` (an error where nothing was answered). A search with no state asks the function for each state at once. The answer gives `by_town` (most matches
first, at most 50; `towns_matched` counts them all), `state_file` (the states searched in their files) and, where
it was read town by town instead, `town_by_town` with why. One town is always read from its own site.

The night's files (`pipeline/state_search.py`, built by `pipeline/state_search_job.py`) keep the decisions in two
more tables, `decision_towns` and `decisions`. A base holds every town's; a delta, each town's that differs from the
base's (by the digest of its `decisions.csv`), which stand for its whole. Each file is saved to disk and read one
town at a time. A town whose file can't be fetched keeps what it had: a base that's due waits for a night when every
town whose decisions it holds can be fetched and read, up to `BASE_MAX_DAYS` (14) old. A base from a release before
decisions is built again the first night.

## Coverage

`archive_coverage` (`pipeline/coverage_query.py`) answers from the states' public coverage files on the
documents host (`PUBLICK_MCP_FILES`): `coverage/<st>.json` (format `publick-coverage`,
`pipeline/coverage_public.schema.json`), and each held municipality's boards in `coverage/<st>/<geoid>.json`,
which the coverage job writes (`pipeline/coverage_job.py`). Each file is cut to the public schema
(`archive_coverage.PUBLIC_SCHEMA`, `DETAIL_SCHEMA`) and checked against it, and one that doesn't fit is
refused, so an answer holds the public schema's fields only. A state with no file yet is answered with an
error that says Publick hasn't published its coverage there yet.

After a state's night, the coverage job also writes `coverage/changes/<st>.json` (format `publick-changes-index`,
`pipeline/changes_index.py`): for each town with a site or an archive, the address of each of its change files
(the site's `data/changes.json`, the archive's `changes.json`), when each was written, and its newest change,
with the town's newest of them (`latest`). It holds no changes itself: a reader that wants a state's changes
since a time reads the files of the towns whose `latest` is after it. A file that's missing (404) is listed
with no times; one that can't be read keeps what the night before's index read of it, marked `unread`, and is
named in the night's warnings, as is an index that can't be written.

With `state` alone, it gives the file's date (`as_of`), the state's counts, the share of its residents
whose municipality's documents are held (`residents_held_share`), what each status means, and its
municipalities by name, a page at a time (`offset`, `limit` up to 500), each with its status, population and
`town`: the name these tools give it, or null for one they don't list. `status` narrows the list to one
status. With `town` (as these tools name it, or a municipality's name with `state`), it gives each match's
sources (status, platform, the dates and counts of the documents held, and for a blocked source its reason in
words, the vendor and since when) and, for a held one, its boards, read from its detail file only then (at
most 20 municipalities for a shared name). Each state's file is parsed once while the reader keeps it. A town's server answers about its own town, a state's about its state.

## The document archive

A town's [document archive](storage.md#the-document-archive) keeps the agendas and minutes its listings
link beyond what its site saved, with their text. `search_documents` and `get_document_text`
(`pipeline/archive_query.py`) read it from the files host over HTTPS, as anyone can, with no keys:

- **Where it is** comes from the town's own export: each saved copy there is at
  `<public_url>/<prefix>/<folder>/<file>`, so the archive is `<public_url>/<prefix>/archive/`. No list of
  towns or prefixes is kept, and a town is covered once it has a saved copy in a bucket and its archive
  has run. A town whose copies are in its site has no archive.
- **Which years** are the years of the town's meetings in the export (and the dates asked for): each is
  `archive/manifests/<year>.json` (`"format": "publick-archive"`, version 1, `ARCHIVE_VERSIONS`), and a
  year with none is no error. A missing file is kept as missing for the reader's ten minutes. A town
  whose archive has no manifest yet is answered with no documents and a note that says so; one whose
  manifests are all empty (no document and no failed link: its listings link nothing its site doesn't
  hold, and its site holds none from the archive's `since` on) with a note that the archive has run and holds none (for dates asked for, none for those dates). A
  town whose links are refused or left linked only has no manifest until one is archived, and keeps the
  first note.
- **A word search** reads the texts (`archive/text/<sha256>.txt`) of the documents its board, kind and
  dates leave, newest first, eight at a time and at most `MAX_TEXTS_PER_SEARCH` (200); the answer counts
  those it didn't read, or couldn't, under `not_searched`. The texts have a cache of their own (64 files),
  so a search doesn't push the towns' files out of the reader's. A file the site already holds (`held`) is
  searched by the text the archive keeps for it; one listed twice for a meeting (the link and the held file) is
  given once, with its text. Held files are the newest, so the 200 texts a search reads reach less far back
  in a busy town: narrow the dates to search further. A held file whose text isn't read yet, and a scan that couldn't be read, are counted
  under `without_archive_text`, and search by board and dates still lists them.
- **A document withheld by hand** (its town's `[full_text] withheld`, [storage](storage.md#the-document-archive))
  is listed with `text_withheld` and no text, is left out of the search file, and `get_document_text` gives a note
  to read the record instead; a withheld transcript has no copy pointed to, its copy being its text.
- **A document** is named by its sha256. Its text comes 30,000 characters at a time (`max_chars` from
  1,000 to 100,000, `next_offset` for the next part). A held file's text is given as any other's, with the
  site's copy, as the export gives it; until its text is read it points to the meeting it's saved for
  (`same_as`), whose summary `get_meeting` gives.

Each document carries the town's address for it (`record`), the archive's copy (`archive_copy`), its
meeting's page where the site lists the meeting, and `text_read_by`: `text extraction` (the PDF's text,
laid out by `pipeline/pdftext.py` or as its text layer has it), `OCR` (a scan, with `ocr_pages` when OCR
read only some of its pages), `a language model's reading of a scan` (a scan OCR couldn't read, whose
summary's reading is kept, and whose note says to check the PDF before quoting it), `machine transcript` (a
recording's speech-to-text transcript, `kind` `transcript`, whose note says it isn't the official record and to
check the recording before quoting it; a word search reads transcripts only when asked for them, with
`kind=transcript`, since each runs to a hundred thousand characters or more), or null where the archive has no text. A Word file the town posted is
marked `converted_from`: its archive copy is a PDF of its text, and the town's file is the record. The text is labeled as the town's own document, not a summary, and text
read by OCR says so and that it may misread words and figures.

## What changed since

`list_changes` (`pipeline/changes_query.py`) answers from the change feeds the runs publish:

- a town's site's `/data/changes.json` (`publick-changes` version 1): a meeting listed, its date, time, place or
  status changed, a document posted or replaced, a summary written;
- its archive's `changes.json` (`publick-archive-changes` version 1): an agenda, minutes, packet or transcript added
  to the archive. An archive-only town has this feed alone.

Each feed lists about the town's last 30 days, newest first, and says from when it is whole (`complete_after`).

`since` is a date (`YYYY-MM-DD`), taken from its start in UTC, which is no later than its start in any US town, or a
time with its offset from UTC (`2026-12-18T14:00:00-05:00`, or `Z`); a time without one is an error. The changes
after it are given oldest first, each with its `town` and `source` (`site` or `archive`), up to `limit` (100, at most
500). `more` says whether there are others, and `next_since` is the moment to ask from for the next page. A page
never ends inside a group of changes at the same moment, so it can run past `limit` and asking from `next_since`
leaves out none of the read towns' changes.

A feed whose `complete_after` is after `since` is marked `incomplete`, with a note pointing to `search_meetings` and
`search_documents` with `date_from` for the earlier changes. A feed not published yet, or one that can't be read, is
named in a note, and the other feed still answers; an entry that can't be read is counted as `unreadable`. Feeds are
kept for up to ten minutes, as the other files are, and the answer says so.

For a state, the server reads the state's changes index, `coverage/changes/<st>.json` on the files host
(`publick-changes-index` version 1, built from the towns' feeds), which gives each town's feeds and its newest change.
It reads only the feeds of the towns that changed after `since`, newest first, at most `MAX_TOWNS_PER_SEARCH` (100),
eight at a time, for up to `READ_SECONDS` (25). The answer counts the towns read, those unchanged and those the index
doesn't list, and names under `towns_not_read`, with their newest change, the towns past the limit or not read in
time, for a reader to ask for by town; while any are named, `more` is true, and `next_since` covers only the towns
read, so a call from it leaves out their changes before it. A town whose archive feed the index doesn't give, at an
address ending `/archive/changes.json`, has its site's feed read alone, with a note on its archive feed. It gives the index's `index_built_at`: a change after it is found by naming
the town. A state with no index yet is an error that says to name a town.

## Scope

A server answers about every town, one state's towns, or one town. Asked about a town outside its scope,
a tool answers with an error that says what it covers.

```
python -m pipeline.meetings_mcp                       # every town
python -m pipeline.meetings_mcp --state ma            # Massachusetts's towns
python -m pipeline.meetings_mcp --town gloucester-ma  # Gloucester alone
```

A town's server reads only that town's files; the others read the town list from the sitemap index.

## Running it

Install its packages, then add it to a client:

```
pip install --require-hashes -r requirements-mcp.txt
```

Claude Code, for one state:

```
claude mcp add publick-ma -- python -m pipeline.meetings_mcp --state ma
```

Claude Desktop (`claude_desktop_config.json`), from the engine's folder:

```json
{
  "mcpServers": {
    "publick": {
      "command": "/path/to/python",
      "args": ["-m", "pipeline.meetings_mcp", "--town", "gloucester-ma"],
      "cwd": "/path/to/publick-engine"
    }
  }
}
```

Over Streamable HTTP, on this machine: `python -m pipeline.meetings_mcp --http --port 8000` serves
`http://127.0.0.1:8000/mcp` (stateless, JSON answers). Try it with the MCP Inspector:
`npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http --method tools/list`.

## Hosted on AWS Lambda

`pipeline/meetings_lambda.py` runs the same server on AWS Lambda, behind a function URL that the sites'
CloudFront distribution sends `/mcp` and `/mcp/*` to on every site. The address sets the scope:

| Address | Answers about |
|---|---|
| `https://publick.org/mcp` | every town |
| `https://publick.org/mcp/<state>` | one state's towns: `https://publick.org/mcp/ma` |
| `https://<town>.publick.org/mcp` | one town: `https://gloucester-ma.publick.org/mcp` |

A state or town is served only when the network's town list (the sitemap index) has it, so a new town is
served from its first build and any other address is a 404. If the list can't be read, a state's address asks
the client to try again (as below), and a town's is served (its server reads only its own files). Any MCP client that speaks Streamable HTTP
adds it by its address alone; it needs no login.

Each request is one stateless Streamable HTTP request, answered with JSON, so any instance answers any
request. Only `POST` is answered; anything else is a 405, as the spec allows a server with no event
stream. Each request is handed to the SDK as accepting JSON only, so a client that also offers to take an
event stream (a notifications stream it asks to listen on) is refused one rather than held open. Browser
clients that need a CORS preflight aren't served: the distribution answers only `POST`.

Each read of a site's file waits at most `READ_TIMEOUT_SECONDS` (10), and a whole request at most
`DEADLINE_SECONDS` (45, or less when the function has less time left): past that the client is asked to try again,
and the request is logged with `"timeout": true`. A search across towns that a slow site holds up is
cut off rather than left to the function's timeout.

An answer asking the client to try again carries `Retry-After` (60 seconds) and is logged with `retry_after`.
It's never a 5xx, which the distribution would replace with the sites' error page. A tool call gets the tool's
error result, a 200 whose text says why and when to try again, which a client hands to its model. Any other
request gets a 429 with a JSON-RPC error carrying the request's `id`, code `-32029`, and `data.retryAfter`.
A notification, or a body that isn't one JSON-RPC request, gets a plain-text 429.

One `SiteReader` is shared by every scope an instance serves (with the town list parsed once while its
file is kept), and the servers are kept built, one
a scope, up to `MAX_SERVERS` (64). The function reads two settings from its environment: `NETWORK` (the
network's address) and `ORIGIN_SECRET`, which it requires in the `x-publick-origin-secret` header, so it
answers only through the distribution. Two more are optional: `PUBLICK_MCP_ARCHIVE_ONLY` (`on`, `true` or `1`)
lists the towns with a document archive and no site of their own, from each state's public coverage file
(`coverage/<st>.json` on the documents host, `PUBLICK_MCP_FILES`, by default `https://files.publick.org`), for
the states the sites are in; unset, the town list is the sitemap's alone. `STATE_SEARCH_FUNCTION` names the
state search function a search by state invokes (above); unset, a state is searched town by town. Such a town is named as the file names
it (`slug`, `pipeline/archive_only.py`'s), never with a name the sitemap has; `list_towns` gives it with `"site": null` and its `archive`, the archive
tools read it, and the tools that read a site's files say it has none. The site's hostname comes in `x-publick-host`, put there by the
distribution's viewer function, since the function URL is asked by its own hostname. The SDK's guard
against DNS rebinding, which it turns on for a server on localhost, is off: the server is on public
addresses, and reached only through the distribution.

Each request is logged as one JSON line: the scope, the status, the JSON-RPC method, the tool's name for a
tool call, the time taken, and the name of the app that sent it: `agent`, the product its `User-Agent`
names (`Claude-User` from `Claude-User/1.0 (...)`, or from a crawler's `Mozilla/5.0 (...; compatible;
Claude-User/1.0; ...)`), and on an `initialize`, `client`, the name it gives itself in `clientInfo`. Each
is cut to the name alone (`APP_NAME`: up to three words, each starting with a letter), so a version, a
URL or a machine's name after it isn't kept, and a value with an `@`, which may hold an email address, is
dropped. A tool's arguments, and so the question, are never logged. A failure the
function caught is logged on a line that starts `FAILED`, and answered with a 500.

### The package

`requirements-mcp-lambda.txt` locks what the function needs: the MCP SDK, requests, and defusedxml (for the
network's sitemap index), nothing else of the engine's. boto3, which a search by state invokes its function
with, is the runtime's own, and imported only when the function is named. `.github/scripts/mcp_lambda.sh` installs it by hash for the function's platform (Python 3.12 on
arm64 with glibc 2.34, binary wheels only), adds the server's modules, compiles them (checked by hash, since a zip keeps times only to two seconds), and zips the lot (about 15 MB). CI's
`mcp-lambda` job builds it on an arm64 runner and checks it as the function runs it: unpacked, with
nothing on the path but the package and Python's own library, it answers `initialize` and `tools/list`, and
its SQLite has FTS5; and it checks the same again in Lambda's own Python 3.12 image, pinned by digest.
Each release attaches the package as `mcp-lambda.zip`, with its SHA-256 in the release notes. The
function's handler is `pipeline.meetings_lambda.handler`.

### The registry's file

`server.json`, at the repository's root, describes the hosted server in the
[MCP Registry](https://registry.modelcontextprotocol.io)'s format: its name (`org.publick/meetings`, under
the reverse of the network's domain), a description of at most 100 characters, the page that describes
the server (`websiteUrl`), its icons (the network's own, as the server also gives them when a client
connects), and the address that answers about every town. Its `version` is the listing's own, moved up
when the file changes, not the engine's. `mcp-publisher validate` checks it against the schema it names.

## How it reads

`pipeline/meetings_query.py` answers the questions over a `Reader`, which gives the town list
(`towns()`), a town's file (`read()`), the decisions of a list of towns (`decisions()`), and a file at a
public address the town's files give (`fetch()`, the archive's). `SiteReader` reads the live sites over
HTTPS and keeps each file for ten minutes, and an archive file that's missing as missing. Another reader (the sites'
bucket, for one) gives the same four methods.

`SiteReader.decisions()` reads each town's `decisions.csv`, eight at a time; a town with a year of
minutes has about 200 KB. It refuses a search over more than `max_towns` towns at once
(`MAX_TOWNS_PER_SEARCH`, 100), asking for a town or a smaller state. A search across towns reads only the
towns the state's search files can't answer for (above).

A file that can't be read (the site down, an answer that isn't the file) is an error that says so. In
a search across towns, a town whose decisions can't be read is left out, and the answer names it under
`not_searched`.

The server reads export format `publick-meetings` version 1 (`EXPORT_VERSIONS`). When the export's
version moves up, add it there once the queries read it.

## Tests

`tests/test_meetings_lambda.py` sends function URL events through the hosted server: each address's
scope, the addresses it doesn't serve, the origin secret, methods other than `POST`, a stream it refuses, the deadline, and what's logged, a prompt's request included.
`tests/test_meetings_query.py` runs every tool against made-up towns' files, with each scope, files that
can't be read, and the server through the MCP SDK's in-process client, its `staff_memo`, `board_prep` and `follow_matter` prompts included. `tests/test_archive_query.py` runs the
archive's tools against a made-up town's archive. `tests/test_state_documents.py` searches a state through a
made-up Lambda client, and town by town where it errs, fails, times out or isn't set; `tests/test_coverage_query.py`
answers from made-up coverage files. `tests/test_changes_query.py` lists changes from made-up feeds and a
made-up state index: paging, incomplete feeds, feeds that can't be read, the towns a state's answer reads and names.
