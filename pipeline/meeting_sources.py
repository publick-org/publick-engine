"""The meeting sources a town can have besides its city's own listings, each with a config table of its own.

A town's city calendar, Agenda Center, CivicClerk, Legistar, PrimeGov and file lists are read by
pipeline/fetch_meetings.py from [meetings]. The sources here are the others: a school district's
website or portal, the state's Open Meetings portal, a city's events calendar or website (ProudCity's,
a WordPress site's The Events Calendar, or a Revize site's pages and calendar), a town's Laserfiche
repository, a city's CivicLive or GovOffice website, Granicus video site or IQM2 portal, a calendar feed, or a page of the year's dates. Each is a [<source>_meetings]
table, and each meeting it lists carries its `source`.

This list is the one place a source is named. The daily update's steps (pipeline/update.py), the
config's tables and the checks run as it's loaded (pipeline/config.py), the order a meeting's listings
are linked and shown in (pipeline/listings.py), which listings carry minutes (pipeline/absences.py),
and the About page's list of who posts the town's meetings (pipeline/build_site.py) are all read from
it. A new source is its module(s) and one entry here, in the place its listings rank.

The order is the order the board's own sources rank in: where a meeting's listings disagree on a link,
the one listed later here is linked (listings.LISTING_ORDER), and where more than one has its minutes,
they're named in this order (absences.MINUTES_ORDER). Sources that only date a meeting (documents=False)
rank below every source of documents, wherever they're listed here.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass


def N_(message: str) -> str:
    """Marks a string for translation, as pipeline.i18n.N_ does: that module imports pipeline.config,
    which reads this one's tables as it loads."""
    return message


# How a source names its config table and its reader's status file. Every module that names either gets it here.
TABLE_SUFFIX = "_meetings"
STATUS_SUFFIX = "_status.json"


def table_of(source: str) -> str:
    """A source's table in the town's config ("boardbook" -> "boardbook_meetings")."""
    return f"{source}{TABLE_SUFFIX}"


def source_of_table(table: str) -> str:
    """The source a table is for ("boardbook_meetings" -> "boardbook")."""
    return table.removesuffix(TABLE_SUFFIX)


def status_file(source: str) -> str:
    """Where a source's reader keeps each run's status, under data/meetings ("boardbook" -> "boardbook_status.json")."""
    return f"{source}{STATUS_SUFFIX}"


def source_of_status_file(name: str) -> str | None:
    """The source a status file under data/meetings is for ("boardbook_status.json" -> "boardbook"), or None for
    another file (status.json, the city's listings')."""
    source = name.removesuffix(STATUS_SUFFIX)
    return source if source and source != name else None


@dataclass(frozen=True)
class MeetingSource:
    # The `source` each meeting it lists carries ("diligent").
    source: str
    # Where it lists a meeting, for "on the ..." on a meeting's and a board's page ("Removed from the ...",
    # "No upcoming meetings are listed on the ..."). Without it, a listing would read as the city calendar's.
    listing: str
    # The daily update's step that reads it, and the module the step runs (python -m), for a source
    # with a reader of its own; None for one pipeline/fetch_meetings.py reads with the city's.
    step: str | None = None
    module: str | None = None
    # The module whose check(config) stops a table that can't work as the config is loaded.
    checker: str | None = None
    # Whether its listings carry a meeting's documents; a calendar feed and a page of dates don't.
    documents: bool = True
    # The table's key for the page the About page links as who posts these meetings.
    page_key: str = "page_url"
    # Whether its pages name it as a school board's source ("School board meetings from the ... website"):
    # False for a city's own website, which posts every board's; the pages then link it as the city's
    # website, at the page its checker module's page_url(table) gives.
    school: bool = True
    # Whether it's a state's portal, listing every public body's meetings in the state (Rhode Island's Open Meetings
    # portal): neither the city's own listing nor a school board's.
    state_portal: bool = False
    # Where it lists a meeting when the town's table is the city's own (school = false in the table): a source a
    # school district or a city can post on (a page of links, a Drive folder) is then named as the city's, not as
    # a school board's. None for a source only a school district's table can be.
    city_listing: str | None = None
    # Where its minutes are posted, for the note on the past meetings page that says where the minutes come
    # from (minutes_sources): a phrase with the link (%(url)s, the page page_key gives) and the name of who posts
    # them (%(name)s, the first of note_names its table gives). Without it, the note names its listing ("on the
    # school district's website").
    note: str | None = None
    note_names: tuple[str, ...] = ("source_name",)
    # Whether it's named among who posts the town's meetings (posted_by): not a meeting made from its recording,
    # which its own page credits.
    posted: bool = True
    # The platform its reader reads, for the daily alert's causes (pipeline/alerts.py): a source's failures are
    # grouped across towns by it. None for a reader of any site (a page of links, a calendar feed), whose
    # table can name the site's platform itself (platform = "Finalsite").
    platform: str | None = None
    # Who runs the platform's service, where that isn't the platform's own name ("Google" for Google Drive), and
    # whether the platform hosts the sites on it: False for software a town runs on its own server (WordPress,
    # Laserfiche), whose refusal is the town's own host's. A refusal says who hosts the refused site (operator()).
    operator: str | None = None
    hosts_site: bool = True
    # Whether its reader's status reports what it couldn't read of a site's document libraries, as
    # pipeline/fetch_civiclive_meetings.py's does (unread, no_library, failing, vanished, minutes_not_replaced, boards'
    # other_folders), for the daily alert (pipeline/network.py library_names()).
    reports_libraries: bool = False
    # The page to link as who posts these meetings, where the table may not name one at page_key: given the table,
    # the page, or None.
    default_page: Callable[[dict], str | None] | None = None

    def is_school(self, table: dict | None) -> bool:
        """Whether the town's table is a school board's source: the source's own default, unless the table says
        it's the city's (school = false), where the source can be (city_listing)."""
        return self.school and not (self.city_listing and isinstance(table, dict) and table.get("school") is False)

    def listing_in(self, table: dict | None) -> str:
        """Where it lists a meeting, for the town's table: city_listing for a city's own table."""
        return self.listing if self.is_school(table) else self.city_listing or self.listing

    def page(self, table: dict) -> str | None:
        """The page the About page links as who posts these meetings, from the town's table."""
        return table.get(self.page_key) or (self.default_page(table) if self.default_page else None)

    @property
    def table(self) -> str:
        return table_of(self.source)

    @property
    def status_file(self) -> str:
        return status_file(self.source)


SOURCES = (
    MeetingSource("drive", N_("school district's Google Drive"), "Fetch School Committee documents",
                  "pipeline.fetch_drive_meetings", platform="Google Drive", city_listing=N_("city's Google Drive"),
                  operator="Google", default_page=lambda table: _first_board_folder(table),
                  # The board the folders are kept for ("School Committee"), else the district.
                  note=N_('on the <a href="%(url)s">%(name)s website</a>'), note_names=("body", "source_name")),
    MeetingSource("finalsite", N_("school district's website"), "Fetch school board meetings",
                  "pipeline.fetch_finalsite_meetings", "pipeline.finalsite", platform="Finalsite"),
    MeetingSource("page", N_("school district's website"), "Fetch school board documents",
                  "pipeline.fetch_page_meetings", "pipeline.linkpage", city_listing=N_("city's website")),
    MeetingSource("diligent", N_("school district's meeting portal"), "Fetch Diligent Community meetings",
                  "pipeline.fetch_diligent_meetings", "pipeline.diligent",
                  platform="Diligent Community"),
    MeetingSource("boardbook", N_("school district's meeting portal"), "Fetch BoardBook meetings",
                  "pipeline.fetch_boardbook_meetings", "pipeline.boardbook",
                  platform="BoardBook"),
    MeetingSource("opengov", N_("state's Open Meetings portal"), "Fetch Open Meetings portal meetings",
                  "pipeline.fetch_opengov_meetings", "pipeline.opengov", state_portal=True),
    MeetingSource("meetingdocs", N_("city's events calendar"), "Fetch the city's meeting documents",
                  "pipeline.fetch_meetingdocs_meetings", "pipeline.meetingdocs"),
    MeetingSource("proudcity", N_("city's website"), "Fetch the city website's meetings",
                  "pipeline.fetch_proudcity_meetings", "pipeline.proudcity", page_key="site_url", school=False,
                  platform="ProudCity"),
    # A Drupal website's meeting notices, read through its JSON:API (pipeline/drupal.py): boston.gov's.
    MeetingSource("drupal", N_("city's website"), "Fetch the city website's meeting notices",
                  "pipeline.fetch_drupal_meetings", "pipeline.drupal", school=False, platform="Drupal",
                  hosts_site=False),
    MeetingSource("wordpress", N_("city's website"), "Fetch the city's WordPress meetings",
                  "pipeline.fetch_wordpress_meetings", "pipeline.tribe", page_key="site_url", school=False,
                  platform="WordPress", hosts_site=False),
    MeetingSource("revize", N_("city's website"), "Fetch the city website's agendas and minutes pages",
                  "pipeline.fetch_revize_meetings", "pipeline.revize", page_key="site_url", school=False,
                  platform="Revize"),
    MeetingSource("revize_calendar", N_("city's events calendar"), "Fetch the city website's calendar",
                  "pipeline.fetch_revize_calendar_meetings", "pipeline.revize", page_key="site_url",
                  school=False, platform="Revize"),
    # A town's GovOffice website (Catalis's): its boards' pages of agendas and minutes, found from its menu.
    MeetingSource("govoffice", N_("city's website"), "Fetch the town's GovOffice agendas and minutes",
                  "pipeline.fetch_govoffice_meetings", "pipeline.govoffice", page_key="site_url", school=False,
                  platform="GovOffice", operator="Catalis"),
    MeetingSource("laserfiche", N_("city's records portal"), "Fetch the town's Laserfiche documents",
                  "pipeline.fetch_laserfiche_meetings", "pipeline.laserfiche", school=False,
                  platform="Laserfiche", hosts_site=False),
    MeetingSource("civiclive", N_("city's website"), "Fetch the city's CivicLive meetings",
                  "pipeline.fetch_civiclive_meetings", "pipeline.civiclive", page_key="index_url", school=False,
                  platform="CivicLive", reports_libraries=True),
    # A city's own Diligent Community portal, under its older name CivicWeb (pipeline/civicweb.py): read as a school
    # district's is ("diligent"), its meetings the city's.
    MeetingSource("civicweb", N_("city's meeting portal"), "Fetch the city's CivicWeb meetings",
                  "pipeline.fetch_civicweb_meetings", "pipeline.civicweb", school=False,
                  platform="Diligent Community"),
    MeetingSource("granicus", N_("city's meeting portal"), "Fetch the city's Granicus meetings",
                  "pipeline.fetch_granicus_meetings", "pipeline.granicus", school=False, platform="Granicus"),
    MeetingSource("iqm2", N_("city's meeting portal"), "Fetch the city's IQM2 meetings",
                  "pipeline.fetch_iqm2_meetings", "pipeline.iqm2", school=False, platform="Granicus IQM2",
                  operator="Granicus"),
    MeetingSource("sharpschool", N_("school district's website"), "Fetch the school district's minutes library",
                  "pipeline.fetch_sharpschool_meetings", "pipeline.sharpschool",
                  platform="SharpSchool"),
    # Read by pipeline/fetch_meetings.py, with the city's listings: they only date a meeting.
    MeetingSource("ical", N_("school district's website"), checker="pipeline.ical", documents=False),
    MeetingSource("schedule", N_("published schedule"), checker="pipeline.schedule", documents=False, page_key="url"),
    # A Town Meeting the town's calendars don't list, made from its recording (pipeline/recording_meetings.py).
    MeetingSource("recording", N_("video channel"), checker="pipeline.recording_meetings", documents=False,
                  posted=False),
)

BY_SOURCE = {s.source: s for s in SOURCES}
TABLES = tuple(s.table for s in SOURCES)
# The sources whose listings carry documents, in the order they rank, and those that only date a meeting.
DOCUMENTS = tuple(s.source for s in SOURCES if s.documents)
DATES_ONLY = tuple(s.source for s in SOURCES if not s.documents)
# Where each lists a meeting.
LISTINGS = {s.source: s.listing for s in SOURCES}
# The sources of a city's own boards, not named as a school board's, whatever the town's table says.
CITY = tuple(s.source for s in SOURCES if not s.school)
# The sources with a reader of their own: one update step each.
READERS = tuple(s for s in SOURCES if s.module)
# The tables of [meetings] that pipeline/fetch_meetings.py reads the city's listings from, and the platform each
# reads (None: any site's), for the daily alert's causes (pipeline/alerts.py). Like a source's table, one can name
# its site's platform itself (platform = "...").
# calendar_feed is a key of [meetings], not a table: the CivicPlus calendar's feed, read when there's no
# [meetings.civicplus].
CITY_READERS = {"agenda_center": "CivicPlus", "civicplus": "CivicPlus", "calendar_feed": "CivicPlus",
                "civicclerk": "CivicClerk", "legistar": "Legistar", "primegov": "PrimeGov", "dnn": "DotNetNuke",
                "file_list": None}
# Who runs each city reader's platform, as a source's operator and hosts_site say for its own: the operator, where
# it isn't the platform's name, or None for software a town runs on its own server. A city reader's platform not
# named here is a hosted service of that name.
CITY_OPERATORS = {"Legistar": "Granicus", "CivicClerk": "CivicPlus", "DotNetNuke": None}
# Where each listing the city's readers name (pipeline/fetch_meetings.py Calendar.name) is read from, for a run
# status from before its refused listings named their table: "city calendar" is read by whichever of these the
# town's [meetings] has.
CITY_LISTINGS = {"Agenda Center": ("agenda_center",), "CivicClerk": ("civicclerk",), "Legistar": ("legistar",),
                 "PrimeGov": ("primegov",), "town website": ("file_list",),
                 "city calendar": ("civicplus", "dnn", "calendar_feed")}


def operator(platform: str | None) -> str | None:
    """Who hosts a site on this platform, for a refusal's words: the platform's operator, else its own name; None
    for software a town runs on its own server, or no platform. A platform no reader declares (a table's own
    platform = "...") is taken as a hosted service of that name."""
    if not platform:
        return None
    for source in SOURCES:
        if source.platform == platform:
            return (source.operator or platform) if source.hosts_site else None
    if platform in CITY_OPERATORS:
        return CITY_OPERATORS[platform]
    return platform


def city_sources(config: dict) -> tuple[str, ...]:
    """The town's sources of its city's own boards: those that always are (CITY), and those whose table says it's
    the city's (school = false)."""
    return CITY + tuple(s.source for s in SOURCES if s.school and not s.is_school(config.get(s.table)))


def listings(config: dict) -> dict[str, str]:
    """Where each source lists a meeting, for the town: LISTINGS, with a city's own table's listing (city_listing)
    for its source."""
    return {s.source: s.listing_in(config.get(s.table)) for s in SOURCES}


def check(config: dict) -> None:
    """Stop a meeting source's table that can't work, as the config is loaded, not partway through a run."""
    for source in SOURCES:
        table = config.get(source.table)
        if not isinstance(table, dict) or "school" not in table:
            continue
        if not isinstance(table["school"], bool):
            raise SystemExit(f"[{source.table}] school in config/{config.get('slug', '')}.toml must be true or false.")
        if source.school and not source.city_listing and table["school"] is False:
            raise SystemExit(f"[{source.table}] in config/{config.get('slug', '')}.toml: school = false (the city's own "
                             "boards' source) is read only for "
                             + ", ".join(f"[{s.table}]" for s in SOURCES if s.city_listing) + ".")
    drive = config.get("drive_meetings")
    if isinstance(drive, dict):
        check_drive(drive, f"[drive_meetings] in config/{config.get('slug', '')}.toml")
    meetings = config.get("meetings", {})
    if meetings.get("civicplus", {}).get("agenda_text") and "agenda_center" in meetings:
        raise SystemExit(f"[meetings.civicplus] agenda_text in config/{config.get('slug', '')}.toml: a town with an "
                         "Agenda Center ([meetings.agenda_center]) has its agendas there, and its calendar's pages "
                         "are read only for the listing their agenda link names.")
    for source in SOURCES:
        if source.checker:
            importlib.import_module(source.checker).check(config)


def city_website(config: dict) -> str | None:
    """The page of the city's own website that posts every board's meetings, from the first source of the
    town's that isn't a school board's (school=False), or None. A table that is the city's own (school = false) is
    one department's page of some boards' minutes, not the website of every board's meetings, so isn't it."""
    for source in SOURCES:
        if not source.school and source.table in config:
            return importlib.import_module(source.checker).page_url(config[source.table])
    return None


def posted_by(config: dict, leave_out: tuple[str, ...] = ()) -> list[dict]:
    """Who posts the town's meetings from each of these sources it has but those left out, as its table names
    them (source_name, and the page to link), in the order they rank."""
    return [{"name": config[s.table]["source_name"],
             "url": s.page(config[s.table]) if s.default_page else config[s.table][s.page_key]}
            for s in SOURCES if s.table in config and s.posted and s.source not in leave_out]


def check_drive(drive: dict, where: str) -> None:
    """A [drive_meetings] table's keys, each read partway through a run (pipeline/fetch_drive_meetings.py): who posts
    the folders, from when, and one of its layouts, with what that layout reads. The page linked as who posts the
    meetings: only a table read by board (body_folders) or a folder a meeting (meetings_folder) may leave it out, for
    that folder."""
    if not (isinstance(drive.get("source_name"), str) and drive["source_name"].strip()):
        raise SystemExit(f"{where} needs source_name, who posts the folders.")
    if not (isinstance(drive.get("since"), str) and drive["since"].strip()):
        raise SystemExit(f"{where} needs since, a quoted date (since = \"2026-01-01\").")
    boards = drive.get("body_folders")
    if drive.get("meetings_folder"):
        if not (isinstance(drive.get("body"), str) and drive["body"].strip()):
            raise SystemExit(f"{where}: meetings_folder needs body, the board whose meetings the folder holds.")
    elif boards is not None:
        # Read only where it names a board's folder (fetch_drive_meetings.read), each a folder's id or a list of them.
        if not (isinstance(boards, dict) and boards and all(
                (isinstance(f, str) and f) or (isinstance(f, list) and f and all(isinstance(x, str) and x for x in f))
                for f in boards.values())):
            raise SystemExit(f"{where}: body_folders names each board's folder, by its id or a list of ids "
                             "(\"Finance Committee\" = \"<folder id>\").")
        # Read only to date a file named by its month alone (fetch_drive_meetings.month_day), so checked here.
        from pipeline.fetch_drive_meetings import MEETS
        meets = drive.get("meets", {})
        if not (isinstance(meets, dict) and all(
                board in boards and isinstance(rule, str) and MEETS.fullmatch(rule.strip())
                for board, rule in meets.items())):
            raise SystemExit(f"{where}: meets gives a board of body_folders its regular day of the month "
                             "(\"Finance Committee\" = \"second Tuesday\"; first to fourth, or last).")
    else:
        missing = [k for k in ("agendas_folder", "minutes_folder", "bodies") if not drive.get(k)]
        if missing:
            raise SystemExit(f"{where} needs meetings_folder (with body), body_folders, or agendas_folder, "
                             f"minutes_folder and bodies; it has no {', '.join(missing)}.")
    if drive.get("meets") is not None and (drive.get("meetings_folder") or boards is None):
        raise SystemExit(f"{where}: meets is read only with body_folders.")
    if not drive.get("page_url") and not _first_board_folder(drive):
        raise SystemExit(f"{where} needs page_url, the page that links the folders, linked as who posts the "
                         "meetings; only a table with meetings_folder, or with body_folders, its first board naming "
                         "a folder, may leave it out.")


def _first_board_folder(table: dict) -> str | None:
    """A [drive_meetings] table without a page_url, read by board (body_folders) or a folder a meeting
    (meetings_folder): its first board's first folder, or its meetings' folder, the folder its meetings link
    (pipeline/fetch_drive_meetings.py)."""
    from pipeline.fetch_drive_meetings import meetings_folder_page
    if (page := meetings_folder_page(table)):
        return page
    boards = table.get("body_folders")
    folders = next(iter(boards.values()), None) if isinstance(boards, dict) else None
    first = folders if isinstance(folders, str) else next(iter(folders), None) if isinstance(folders, list) else None
    return f"https://drive.google.com/drive/folders/{first}" if isinstance(first, str) and first else None


@dataclass(frozen=True)
class CitySource:
    """A reader of the city's own minutes, from a table of [meetings] (pipeline/fetch_meetings.py) or from
    [archive], for the note on where the minutes come from (minutes_sources)."""
    # Its table: "meetings.civicclerk", or "archive".
    key: str
    # Where its minutes are posted: a phrase with the link (%(url)s).
    note: str
    # The page the phrase links, from the town's config.
    url: Callable[[dict], str | None]
    # The key in its table of the day it collects minutes from.
    since_key: str = "since"

    def table(self, config: dict) -> dict | None:
        found = config
        for part in self.key.split("."):
            found = found.get(part) if isinstance(found, dict) else None
        return found if isinstance(found, dict) else None


def _legistar_url(config: dict) -> str:
    from pipeline import legistar
    table = config["meetings"]["legistar"]
    return table.get("site_url") or legistar.site_url(table["client"])


def _primegov_url(config: dict) -> str:
    from pipeline import primegov
    return primegov.portal_url(config["meetings"]["primegov"]["client"])


# The city's own readers whose listings carry minutes, in the order their notes are given: [archive], and each
# reader pipeline/fetch_minutes.py takes linked minutes from (its LINKED; tests/test_meeting_sources.py checks
# each has its entry here). A calendar that only lists meetings (CivicPlus's, a calendar feed, a DotNetNuke
# calendar's agendas) has none. "city's" is worded for a town on a town's site (i18n.TOWN_WORDING).
CITY_SOURCES = (
    CitySource("archive", N_('on the <a href="%(url)s">city\'s Archive Center</a>'),
               lambda c: c.get("meetings", {}).get("base_url", "").rstrip("/") + "/" + c["archive"]["index"]
               if c.get("meetings", {}).get("base_url") and c["archive"].get("index") else None,
               since_key="minutes_since"),
    CitySource("meetings.civicclerk", N_('on the city\'s <a href="%(url)s">meeting portal</a> (CivicClerk)'),
               lambda c: c["meetings"]["civicclerk"].get("portal_url")),
    CitySource("meetings.agenda_center", N_('in the <a href="%(url)s">city\'s Agenda Center</a>'),
               lambda c: c["meetings"]["agenda_center"]["base_url"].rstrip("/") + "/AgendaCenter"),
    CitySource("meetings.legistar", N_('on the city\'s <a href="%(url)s">Legistar site</a>'), _legistar_url),
    CitySource("meetings.primegov", N_('on the city\'s <a href="%(url)s">meeting portal</a> (PrimeGov)'), _primegov_url),
    CitySource("meetings.file_list", N_('on the <a href="%(url)s">city\'s minutes and agendas page</a>'),
               lambda c: c["meetings"]["file_list"].get("documents_url")),
)


def minutes_sources(config: dict) -> list[dict]:
    """Where the town's minutes come from, for the note on the past meetings page: each of its sources whose
    listings carry documents, the city's own first (CITY_SOURCES), then the others in the order they rank,
    each from its own entry. Each is {"note": its phrase, to be translated and given the url, "url": the page,
    "listing": its listing's wording, for a source with no note of its own, "name": who posts them, as its table
    names them, "since": the day it collects minutes from, or None}. A source whose board posts its minutes
    elsewhere (minutes = false) is left out. A source with no page to link is left out, and one whose page another names."""
    found = []
    for source in CITY_SOURCES:
        table = source.table(config)
        url = source.url(config) if table is not None else None
        if url:
            found.append({"note": source.note, "url": url, "listing": None, "name": None,
                          "since": table.get(source.since_key)})
    for source in SOURCES:
        table = config.get(source.table)
        # A source whose board posts its minutes elsewhere (minutes = false) carries none (absences.minutes_source).
        carries = source.documents and isinstance(table, dict) and table.get("minutes", True)
        url = source.page(table) if carries else None
        if url:
            # A page the table doesn't name (a board's Drive folder) is linked as its listing, not by its own note,
            # and so is a city's own table's (school = false: "on the city's website"), whose note is a district's.
            note = source.note if table.get(source.page_key) and source.is_school(table) else None
            found.append({"note": note or N_('on the <a href="%(url)s">%(listing)s</a>'), "url": url,
                          "listing": source.listing_in(table),
                          "name": next((table[k] for k in source.note_names if table.get(k)), ""),
                          "since": table.get("since")})
    linked = set()
    return [f for f in found if not (f["url"] in linked or linked.add(f["url"]))]
