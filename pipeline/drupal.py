"""A city's meetings and agendas from the meeting notices on its Drupal website.

Drupal sites can serve their content through JSON:API, a core module: /jsonapi/node/<type> lists the
nodes ("pages") of one content type, with their fields, and `include` adds the entities they refer to
(paragraphs, files, taxonomy terms) to the same answer. boston.gov posts every Open Meeting Law notice in
the city as a node of the type "public_notice", about 1,200 a year from every board, the City Council and
its committees included, and serves them that way (/jsonapi/node/public_notice, open to anyone).

A notice has:
- its title ("Zoning Board of Appeal Hearing", "City Council Committee on Ways and Means Hearing on
  Docket #1236"), and its page (path.alias, "/public-notices/16690681");
- the meeting's date and time (field_public_notice_date: its start, with its UTC offset, and its end);
- whether it's cancelled (field_cancelled);
- its notice text (field_intro_text), and the agenda typed in as "discussion topics" (field_drawer,
  paragraphs each with a title and a description);
- its files (field_links, paragraphs each with a title and a file): the clerk's filed posting ("Official
  Filed Posting", "Official Revised Filed Posting", "Official Filed Agenda"), and others (a docket);
- where it's held (field_address: address_line1 "Zoom", or a room);
- the departments that posted it (field_contact: "City Council", "Licensing Board") and the neighborhoods
  it concerns (field_multiple_neighborhoods: "Dorchester", "Citywide"), taxonomy terms.

These names are boston.gov's, and FIELDS gives them; another Drupal site's names go in
[drupal_meetings.fields], and its content type in content_type.

A notice's board comes from its title: [drupal_meetings.bodies] maps names, or words in them, to boards
(the longest found wins), else from the first of its departments that [drupal_meetings.departments] maps
to a board. A notice with neither is reported, not guessed at, and isn't recorded. exclude_pattern leaves
out notices that aren't a board's meeting the town follows by their title (a charter school's board).
"Cancelled" in a title cancels the meeting too (pipeline/meeting_names.py), and "Special" makes it a
special meeting.

The agenda is the notice's latest filed posting (a file whose title matches agenda_files, and not
"cancel"); a revised posting is a new version of it. A notice with no such file has its discussion topics
saved as the agenda, a PDF of their text (pipeline/htmlfile.py), when it has any: the City Council's
weekly meeting is posted that way. A notice with neither has no agenda yet (the council's meetings are
posted in January for the year, and their order of business filled in later). The notice's other files
are kept as links, never downloaded.

This module has the parts that need no network or storage; the run is pipeline/fetch_drupal_meetings.py.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from pipeline import dates, htmlfile, wordpress
from pipeline.meeting_names import find_board, parse_name, words

SOURCE = "drupal"
# What on a site's pages says it's Drupal (its generator tag), for the daily alert's causes (pipeline/platforms.py).
SITE_MARK = 'content="Drupal'
# The most nodes one page of a JSON:API listing holds (Drupal's own ceiling).
PAGE_SIZE = 50
# boston.gov's names for a notice's fields, and their paragraphs' and files'. Each may be given another in
# [drupal_meetings.fields].
FIELDS = {
    "date": "field_public_notice_date",
    "cancelled": "field_cancelled",
    "intro": "field_intro_text",
    "address": "field_address",
    "topics": "field_drawer",
    "topic_title": "field_title",
    "topic_text": "field_description",
    "files": "field_links",
    "file_title": "field_title",
    "file": "field_document",
    "departments": "field_contact",
    "neighborhoods": "field_multiple_neighborhoods",
}
# Which of a notice's files is its agenda, by its title (the last of them, as a revised posting is added after
# the first), and which is never one.
AGENDA_FILES = r"posting|agenda"
# A title that may name more than one board ([drupal_meetings] joint_pattern): "Joint Hearing". A title without
# it is one board's, whatever else it names. A city whose joint hearings say only "Committees on A and B" sets its
# own.
JOINT = r"\bjoint\b"
NOT_AGENDA = re.compile(r"cancel|postpone", re.I)
# The kinds of file saved as an agenda: a PDF, or a Word file (saved as a PDF of its text, pipeline/wordfile.py).
DOCUMENT_TYPES = ("application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
# A docket's number in a title ("Hearing on Docket #1236", "on Dockets #1236 and #1544"), left out of the name a
# notice is reported by, so a committee's hearings share one.
DOCKETS = re.compile(r"\s*\b(?:on\s+)?dockets?\s*#?\s*\d+(?:\s*(?:[,&\-–]\s*)?(?:and\s+)?#?\s*\d+)*", re.I)


def fields(settings: dict) -> dict:
    """The field names a site's notices use: FIELDS, with the town's own in their place."""
    return {**FIELDS, **settings.get("fields", {})}


def content_type(settings: dict) -> str:
    return settings.get("content_type", "public_notice")


def api_url(settings: dict) -> str:
    """'https://www.boston.gov' -> 'https://www.boston.gov/jsonapi/node/public_notice'."""
    return f"{settings['site_url'].rstrip('/')}/jsonapi/node/{content_type(settings)}"


def page_url(settings: dict) -> str:
    """The page the About page links as where the city posts its meetings."""
    return settings["page_url"]


# ---- The listing --------------------------------------------------------------------------

def includes(settings: dict) -> str:
    """The entities a notice refers to that come in the same answer: its topics, its files and their file
    entities, its departments, and its neighborhoods."""
    f = fields(settings)
    return ",".join([f["topics"], f["files"], f"{f['files']}.{f['file']}", f["departments"], f["neighborhoods"]])


def listing_params(settings: dict, since: str, changed_from: int | None = None) -> dict:
    """The listing's query: the notices of meetings from `since` on changed at or after `changed_from` (a Unix time:
    JSON:API compares a node's `changed` with a number, and ignores a date written out), or all of them, the least
    recently changed first and then by node id, so that paging by offset neither skips nor repeats one changed in
    the same second as another, with what each refers to."""
    path = f"{fields(settings)['date']}.value"
    params = {"sort": "changed,drupal_internal__nid", "page[limit]": PAGE_SIZE, "include": includes(settings),
              "filter[since][condition][path]": path, "filter[since][condition][operator]": ">=",
              "filter[since][condition][value]": since}
    if changed_from is not None:
        params.update({"filter[changed][condition][path]": "changed", "filter[changed][condition][operator]": ">=",
                       "filter[changed][condition][value]": str(changed_from)})
    return params


def by_id_params(settings: dict, nids: list[str], full: bool = True) -> dict:
    """A query for the notices of these node ids (at most PAGE_SIZE): with what they refer to, or (full false)
    only their ids, to see which the site still lists."""
    params = {"page[limit]": PAGE_SIZE, "filter[nids][condition][path]": "drupal_internal__nid",
              "filter[nids][condition][operator]": "IN"}
    for i, nid in enumerate(nids):
        params[f"filter[nids][condition][value][{i}]"] = nid
    if full:
        params["include"] = includes(settings)
    else:
        params[f"fields[node--{content_type(settings)}]"] = "drupal_internal__nid"
    return params


def next_page(doc: dict) -> str | None:
    """The address of the listing's next page, if it has one."""
    found = (doc.get("links") or {}).get("next")
    return found.get("href") if isinstance(found, dict) else found or None


def changed_at(notice: dict) -> int:
    """When a notice was last changed, as a Unix time."""
    return int(datetime.fromisoformat(str(notice["changed"]).replace("Z", "+00:00")).timestamp())


# ---- A notice -----------------------------------------------------------------------------

def _text(value) -> str:
    """A text field's HTML: its processed value, else its raw value, else the string itself."""
    if isinstance(value, dict):
        return value.get("processed") or value.get("value") or ""
    return value if isinstance(value, str) else ""


def _refs(node: dict, name: str) -> list[dict]:
    """The entities a node's relationship field refers to, as a list."""
    data = ((node.get("relationships") or {}).get(name) or {}).get("data")
    if data is None:
        return []
    return data if isinstance(data, list) else [data]


def _when(value, tz: ZoneInfo) -> tuple[datetime | None, datetime | None]:
    """A date field's start and end in the town's time: {"value": ..., "end_value": ...}, or a time alone."""
    start, end = (value.get("value"), value.get("end_value")) if isinstance(value, dict) else (value, None)

    def local(text):
        if not text:
            return None
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return moment.astimezone(tz) if moment.tzinfo else moment.replace(tzinfo=tz)
    return local(start), local(end)


def _place(value) -> str:
    """Where a notice's meeting is, from its address field: its first lines ("Zoom"; "Boston City Hall, Room
    801"), or the field's text."""
    if isinstance(value, dict):
        return ", ".join(str(value[k]).strip() for k in ("address_line1", "address_line2")
                         if value.get(k) and str(value[k]).strip())
    return " ".join(str(value or "").split())


def parse_notice(node: dict, included: dict, settings: dict, tz: ZoneInfo) -> dict:
    """What a notice says: its node id, page, title, when it was changed, the meeting's date, start and end time,
    whether it's cancelled, where it is, its departments and neighborhoods, its agenda file (the latest filed
    posting), its other files (as links), and its agenda as typed in (the notice's text and its topics, as
    paragraphs)."""
    f, a = fields(settings), node["attributes"]
    site = settings["site_url"].rstrip("/") + "/"
    nid = str(a.get("drupal_internal__nid") or node["id"])
    alias = (a.get("path") or {}).get("alias")
    raw = a.get(f["date"])
    start, end = _when(raw, tz)
    # A date with no time of day ("2026-12-15") gives the meeting no start time.
    timed = "T" in str(raw.get("value") if isinstance(raw, dict) else raw)

    def entities(name):
        return [included[key] for key in ((r["type"], r["id"]) for r in _refs(node, name)) if key in included]

    topics = []
    for paragraph in entities(f["topics"]):
        title = " ".join(str(paragraph["attributes"].get(f["topic_title"]) or "").split())
        text = htmlfile.paragraphs(_text(paragraph["attributes"].get(f["topic_text"])))
        if title or text:
            topics.append([title, *text] if title else text)
    files = []
    for paragraph in entities(f["files"]):
        file = next((included.get((r["type"], r["id"])) for r in _refs(paragraph, f["file"])), None)
        if not file:
            continue
        attrs = file["attributes"]
        uri = attrs.get("uri") or {}
        url = uri.get("url") if isinstance(uri, dict) else None
        if not url:
            continue
        url = urljoin(site, url)
        files.append({"title": " ".join(str(paragraph["attributes"].get(f["file_title"]) or "").split()),
                      "url": url, "file": attrs.get("filename") or unquote(urlsplit(url).path.rsplit("/", 1)[-1]),
                      "type": attrs.get("filemime")})
    agenda = agenda_file(files, settings)
    if not a.get("changed"):
        raise ValueError("no changed time")
    datetime.fromisoformat(str(a["changed"]).replace("Z", "+00:00"))
    return {
        "nid": nid,
        "url": urljoin(site, alias.lstrip("/")) if alias else f"{site}node/{nid}",
        "title": " ".join(wordpress.rendered(a.get("title") or "").split()),
        "changed": a.get("changed"),
        "date": start.date().isoformat() if start else None,
        "start_time": start.strftime("%H:%M") if start and timed else None,
        "end_time": end.strftime("%H:%M") if end and start and timed and end.date() == start.date() else None,
        "cancelled": bool(a.get(f["cancelled"])),
        "location": _place(a.get(f["address"])),
        "departments": [e["attributes"].get("name") for e in entities(f["departments"]) if e["attributes"].get("name")],
        "neighborhoods": [e["attributes"].get("name") for e in entities(f["neighborhoods"])
                          if e["attributes"].get("name")],
        "agenda_file": agenda,
        "links": [{"url": x["url"], "text": x["title"] or x["file"]} for x in files if x is not agenda],
        "intro": htmlfile.paragraphs(_text(a.get(f["intro"]))),
        "topics": topics,
    }


def parse_listing(doc: dict, settings: dict, tz: ZoneInfo, errors: list | None = None) -> list[dict]:
    """A JSON:API answer's notices (parse_notice). A notice that can't be read (a field of an unexpected shape) is
    left out and reported in `errors`, so one notice never stops the rest."""
    included = {(e["type"], e["id"]): e for e in doc.get("included") or [] if isinstance(e, dict) and "id" in e}
    data = doc.get("data") or []
    found = []
    for node in data if isinstance(data, list) else [data]:
        try:
            found.append(parse_notice(node, included, settings, tz))
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            nid = (node.get("attributes") or {}).get("drupal_internal__nid") if isinstance(node, dict) else None
            if errors is not None:
                errors.append(f"{api_url(settings)}: notice {nid or '?'} couldn't be read ({e!r})")
    return found


def agenda_file(files: list[dict], settings: dict) -> dict | None:
    """A notice's agenda among its files: the last whose title matches agenda_files and doesn't say "cancel", of a
    kind that's read (DOCUMENT_TYPES, or a .pdf or .docx where the site gives no type)."""
    pattern = re.compile(settings.get("agenda_files", AGENDA_FILES), re.I)
    found = [x for x in files if pattern.search(x["title"] or x["file"]) and not NOT_AGENDA.search(x["title"])
             and (x["type"] in DOCUMENT_TYPES if x["type"] else x["file"].lower().endswith((".pdf", ".docx")))]
    return found[-1] if found else None


def agenda_text(notice: dict) -> list[str]:
    """The agenda typed into a notice, as paragraphs: its text, then each topic's title and description. None
    where it has no topics: the notice's text alone is the meeting's notice, not its agenda."""
    if not notice["topics"]:
        return []
    return [*notice["intro"], *(p for topic in notice["topics"] for p in topic)]


# ---- Boards -------------------------------------------------------------------------------

def name_of(title: str) -> str:
    """A title without its dates, docket numbers or status, as a board's notices share it: "City Council Committee
    on Ways and Means Hearing on Docket #1236" -> "City Council Committee on Ways and Means Hearing"."""
    return parse_name(DOCKETS.sub(" ", dates.without_dates(title)))["title"].strip(" ,-–:")


def excluded(title: str, settings: dict) -> bool:
    """Whether exclude_pattern leaves a title out."""
    exclude = settings.get("exclude_pattern")
    return bool(exclude and re.search(exclude, title, re.I))


def boards_named(text: str, bodies: dict[str, str]) -> list[str]:
    """Every board a title names ([drupal_meetings.bodies]), in the order it names them; a name found inside a
    longer one found ("Government Operations" in "Ways and Means and Government Operations") is the longer one's,
    and so is a board whose name is in another's found."""
    text = words(text)
    found = [(text.index(words(k)), words(k), target) for k, target in bodies.items() if words(k) in text]
    found = [(at, k, t) for at, k, t in found if not any(k != o and k in o for _, o, _ in found)]
    boards = list(dict.fromkeys(t for _, _, t in sorted(found)))
    # "City Council" inside "City Council Committee on Government Operations" is the committee's name, not a
    # second board (as identity.joint_boards).
    return [b for b in boards if not any(b != o and words(b) in words(o) for o in boards)]


def joint_name(boards: list[str]) -> str:
    """A joint meeting's board, as identity.display_body names one: 'Joint A and B', A and B in order of name."""
    names = sorted(boards)
    return "Joint " + ", ".join(names[:-1]) + " and " + names[-1]


def says_joint(title: str, settings: dict) -> bool:
    """Whether a title says it may name more than one board (joint_pattern)."""
    return bool(re.search(settings.get("joint_pattern", JOINT), title, re.I))


def joint_unnamed(title: str, settings: dict) -> bool:
    """Whether a title says it's joint but names fewer than two boards of bodies: a committee to add to bodies, or a
    joint meeting with a body the town doesn't follow."""
    return says_joint(title, settings) and len(boards_named(DOCKETS.sub(" ", dates.without_dates(title)),
                                                            settings.get("bodies", {}))) < 2


def board_for(title: str, departments: list[str], settings: dict) -> str | None:
    """The board a notice is of: the one its title names ([drupal_meetings.bodies], the longest found), or, where
    the title says it may name more than one (joint_pattern) and names two or more, their joint meeting
    (joint_name); else the first of its departments [drupal_meetings.departments] maps to one."""
    text = DOCKETS.sub(" ", dates.without_dates(title))
    bodies = settings.get("bodies", {})
    if says_joint(text, settings):
        found = boards_named(text, bodies)
        if len(found) > 1:
            return joint_name(found)
    found = find_board(text, [], bodies)
    if found:
        return found
    mapped = settings.get("departments", {})
    return next((mapped[d] for d in departments if d in mapped), None)


def board_names(bodies: dict[str, str]) -> set[str]:
    """Every way a title may give a board's name, as words() writes them: each name in bodies, the board's own name,
    and the board's name from that name on ("arts culture entertainment tourism and special events", in "Committees
    on Government Operations and Arts, Culture, Entertainment, Tourism and Special Events")."""
    names = set()
    for key, board in bodies.items():
        key, board = words(key), words(board)
        names |= {key, board} | ({board[board.index(key):]} if key in board else set())
    return names


def meeting_info(notice: dict, settings: dict) -> dict | None:
    """A notice's board, status and whether it's a special meeting; None for one exclude_pattern leaves out, or
    one with no board."""
    if excluded(notice["title"], settings):
        return None
    body = board_for(notice["title"], notice["departments"], settings)
    if not body:
        return None
    title = dates.without_dates(notice["title"])
    status = "cancelled" if notice["cancelled"] else parse_name(title, [body], {})["status"]
    # Special only where the title says so beside its boards' names: "Committee on Arts, Culture, Entertainment,
    # Tourism and Special Events" is a board, not a special meeting of it.
    rest = words(title)
    for name in sorted(board_names(settings.get("bodies", {})) | {words(body)}, key=len, reverse=True):
        rest = rest.replace(name, " ")
    return {"body": body, "status": status, "special": " special " in rest}


# ---- The town's config --------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [drupal_meetings] table, checked when its config is loaded."""
    settings = config.get("drupal_meetings")
    if settings is None:
        return
    where = f"[drupal_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("site_url", "page_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the website's address, the page of its notices, who "
                         "posts them, and the first meeting date to collect.")
    for key in ("site_url", "page_url"):
        if not re.match(r"https?://[^/\s]+", str(settings[key])):
            raise SystemExit(f'{where}: {key} must be a web address, like "https://www.boston.gov".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-07-01".')
    if not re.fullmatch(r"[a-z0-9_]+", str(settings.get("content_type", "public_notice"))):
        raise SystemExit(f'{where}: content_type must be a Drupal content type\'s machine name, like "public_notice".')
    names = settings.get("fields", {})
    if not isinstance(names, dict) or not all(k in FIELDS and isinstance(v, str) and re.fullmatch(r"[a-z0-9_]+", v)
                                              for k, v in names.items()):
        raise SystemExit(f"{where}: fields may only name these fields, each a machine name like \"field_date\": "
                         f"{', '.join(FIELDS)}.")
    for key, what in (("bodies", "meeting titles, or words in them"), ("departments", "department names")):
        value = settings.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(v, str) and v for v in value.values()):
            raise SystemExit(f'{where}: {key} must map {what} to board names, like "Zoning Board of Appeal" = '
                             '"Zoning Board of Appeal".')
    if not settings.get("bodies") and not settings.get("departments"):
        raise SystemExit(f"{where} needs bodies, departments, or both: the board each notice is of.")
    if "joint_pattern" in settings and not str(settings["joint_pattern"]).strip():
        raise SystemExit(f"{where}: joint_pattern can't be empty: it would make every title joint.")
    for key in ("exclude_pattern", "agenda_files", "joint_pattern"):
        if key in settings:
            try:
                re.compile(settings[key])
            except (re.error, TypeError) as e:
                raise SystemExit(f"{where}: {key} isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run",):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
