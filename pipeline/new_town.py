"""Start a new town's folder: what the city uses, its codes and wards, and a config to finish by hand.

Run from the network repository (publick-org/publick.org), with the engine on
PYTHONPATH, as for building a town:

    python -m pipeline.new_town Beverly MA https://www.beverlyma.gov

It does what the network's ADDING-A-TOWN.md does by hand, step by step, and
leaves the rest marked for a person:

1. What the city uses. A CivicPlus site's Agenda Center, Archive Center, and
   calendars (each calendar's name, and how many of its events are meetings),
   or a CivicClerk portal (<city>.portal.civicclerk.com), or a ProudCity site's
   meeting posts (wp-proud-core on its homepage, and the last year's posts from
   /wp-json/wp/v2/meetings: a [proudcity_meetings] table whose bodies are the
   names its titles begin with, for a person to map), or a WordPress site
   with The Events Calendar (tribe/events/v1 among the namespaces /wp-json/
   lists: a [wordpress_meetings] table of its event categories, those that
   name a kind of body taken, the others left commented out, for a person to
   map). A Laserfiche repository the homepage links, or one of the pages it
   links for agendas or minutes, is read too, by its portal's search: a
   [laserfiche_meetings] table whose bodies are the boards its newest
   agendas and minutes name, for a person to map, with download = false
   where the portal answers a file's download with a browser check (one
   file is asked for, to see). A Revize site (RZ.webspace on its homepage) gets
   a [revize_meetings] table of its boards' "Agendas & Minutes" pages, found on
   the lists its homepage links (index, which each run reads again for a board
   added later), and a [revize_calendar_meetings] table of its calendars whose
   events are mostly meetings and the bodies their titles name, for a person to
   map (find_revize()). A CivicLive site (its files on CivicLive's hosts) has
   its page of boards found from the homepage's links ("Municipal Meetings"
   first) and each board's page read: a [civiclive_meetings] table of that
   page, with the pages that have no document library excluded. A GovOffice
   site (Catalis's: its design under /repository/designs/templates/GO_, or
   its footer) has its menu's pages of agendas, minutes and boards found, and a
   few read to see their files are dated: a [govoffice_meetings] table of the
   site alone, which finds its boards' pages itself (find_govoffice()). A Rhode Island
   town's bodies on the Secretary of State's Open Meetings portal, where every
   public body files its agendas and minutes, are found by the town's name as
   their prefix (find_opengov()): an [opengov_meetings] table that reads every
   body under it (every_body), with nothing to map, beside any platform of the
   town's own. A site that answers
   with a browser check ("Just a moment...") stops here: Publick never works
   around one, and asks the town to allow its crawler. So does a meeting
   platform the engine doesn't read, since that reader is its own piece of
   work. The school district's website (--school-site, or the homepage's
   link to "... Public Schools" or "Schools") is asked for at one address: a browser check
   there is said (Finalsite's, by the site's marks or its host's DNS names),
   never worked around, and the config points to the town's own posting of
   the school board, or states the gap (find_school_site()). Two or three
   minutes files are downloaded, to see whether they're scans, which the
   model transcribes at a cost every month. SeeClickFix's
   places named for the town are listed; the organization ID is a person's to
   confirm, since the issues listing that showed a city's activity now needs a
   login.
2. Codes. The BLS area (la.area), and the Census place or town derived from
   it, in any state; then the state's own codes for [finance] and [schools],
   from its lookups module (pipeline/states/<st>/lookups.py): Massachusetts's
   DLS name and DOR code and DESE district, Connecticut's OPM code and EdSight
   district, New Hampshire's DRA and Department of Education names, Maine's
   MRS name, parcel GEOCODE and single-family land use, Rhode Island's
   Division of Municipal Finance name and RIDE district, and Vermont's PVR
   name and Agency of Education codes. A regional district, or an answer the
   state's sources don't give, is left for a person, with what was found.
3. Wards. From a statewide layer, where the state has one: MassGIS's 2022
   wards and precincts in Massachusetts, NH GRANIT's 2022 voting wards in New
   Hampshire, RIGIS's 2022 voting precincts in Rhode Island, written to
   data/static/ laid out as the live towns' files are (population from the
   layer, or from the 2020 census blocks). Elsewhere, the city's own GIS, by
   hand.
4. Officials: an empty skeleton. Never filled in from any source: a person
   does that from the city's own pages.
5. The config, started from the closest live town (the same meeting platform
   and state): its shared settings, the answers above, and colors from the
   city's stylesheet. What the network's layers give every town, or every town
   in the state (defaults/network.toml, defaults/states/<st>.toml: see
   pipeline/config.py), is left out. An empty [digest]: a town joins the
   weekly digest at launch, with the network's signup settings.
6. Checks, in a copy of the folder, so the town's data/ stays empty: build
   with no data, fetch a few weeks of meetings (--full: everything from
   `since`), build again, run the site checks, check that the meetings held
   lately have their agendas (pipeline.launch_check), and list the meetings
   shown as one (pipeline.listings).

Everything left for a person is a comment starting "# To fill in:" in the
config. The report lists each one, with what was found and where each answer
came from. A town's site checks fail while any is left
(site_checks/test_town_site.py), so a config can't be merged half done.

Usage:
    python -m pipeline.new_town <Town> <state> <city website URL> [--network DIR] [--out DIR]
                                [--report FILE] [--full] [--no-checks]
"""

from __future__ import annotations

import argparse
import colorsys
import html
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib import import_module
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

import requests
from pypdf import PdfReader

from pipeline import (
    agendacenter, civicclerk, civiclive, civicplus, contentitems, dates, fetch_place, finalsite, governing_check, govoffice, laserfiche, legistar, meeting_sources, opengov, primegov, proudcity, revize,
    tribe, wordpress, wpdocs,
)
from pipeline import contrast as color_pairs
from pipeline import http, states
from pipeline.config import ENGINE_DIR, NETWORK_ENV, fill, layer_files, read_config, read_toml
from pipeline.fetch_meetings import BOARD_WORD, matches
from pipeline.http import FetchError, NetworkBlock, PoliteClient, is_browser_check
from pipeline.linkpage import links_in
from pipeline.meeting_names import GOVERNING, parse_name, words

# The states the helper starts a town in, by code: each with a package in pipeline/states/, which gives its name and
# FIPS code.
STATES = states.packaged()
# Portal categories that aren't a board: their meetings are named for the board instead.
CATCH_ALL = {"general", "other", "miscellaneous", "uncategorized", "meetings", "events"}
# Each state's own codes and wards, as the helper looks them up (pipeline/states/ma/lookups.py says what each
# module gives). What a state's sources don't answer is marked to fill in.
LOOKUPS = {state: f"pipeline.states.{state.lower()}.lookups" for state in STATES}
FILL_IN = "To fill in:"

BLS_AREAS = "https://download.bls.gov/pub/time.series/la/la.area"
CENSUS_REPORTER = "https://api.censusreporter.org/1.0/geo/latest"
SEECLICKFIX_PLACES = "https://seeclickfix.com/api/v2/places"

# Meeting platforms the engine doesn't read, found by their marks on the city's homepage.
OTHER_PLATFORMS = {"Govstack": r"govstack", "Legistar, without its public API": r"legistar\.com", "BoardDocs": r"boarddocs\.com",
                   "Municode Meetings": r"municodemeetings\.com", "Drupal": r'name="Generator" content="Drupal'}
# What on a site's homepage says it's WordPress: its files' folder, or its REST API's link.
WORDPRESS = re.compile(r"/wp-content/|/wp-json/|api\.w\.org")
# Platforms the engine reads that the helper doesn't set up: a config by hand, from the town named.
BY_HAND = {"a GovOffice site whose pages of agendas and minutes the helper found no dated files on "
           "([govoffice_meetings], as Alna's)": r"/repository/designs/templates/GO_|Government Websites by Catalis",
           "a DotNetNuke calendar ([meetings.dnn], as Manchester's)": r"DotNetNuke|dnn_ctr",
           # A Revize site whose boards' pages and calendar weren't found (find_revize()).
           "a Revize website ([revize_meetings] for its boards' Agendas & Minutes pages, as Quincy's, and "
           "[revize_calendar_meetings] for its calendar, as Fall River's), whose boards' pages and calendar of "
           "meetings the helper didn't find": revize.WEBSPACE.pattern,
           "a Diligent Community portal ([diligent_meetings], as Burlington's)":
               r"community\.highbond\.com|diligent\.community|diligentoneplatform",
           "a CivicLive website whose page of boards the helper didn't find from its homepage ([civiclive_meetings], "
           "as Lynn's)": civiclive.MARK,
           # A Granicus video site's listing pages or player, not Legistar's (legistar.com).
           "a Granicus video site's views ([granicus_meetings], as Stamford's)":
               r"[\w-]+\.granicus\.com/(?:ViewPublisher|MediaPlayer|AgendaViewer)\.php|[\w-]+\.granicus\.com/player/clip/",
           "a Granicus IQM2 portal ([iqm2_meetings], as Providence's)": r"[\w-]+\.iqm2\.com"}
# A calendar event that is a meeting, by its title: one naming a public body (the engine's words for one,
# fetch_meetings.BOARD_WORD), or a meeting or hearing of any kind.
MEETING = r"\b(meetings?|hearings?)\b"
# The months of a city's calendars read: three back, this one, and two ahead.
CALENDAR_MONTHS = 6
# A calendar read lists at least this many meetings in those months: a board that meets has more than
# one, and a calendar with a single hearing (Beverly's and Waltham's planning departments') is the
# Agenda Center's business.
MIN_MEETINGS = 2
# The most of the homepage's links to its agendas or minutes read for a link to a Laserfiche repository.
LASERFICHE_PAGES = 3
AGENDAS_LINK = re.compile(r"\b(?:agendas?|minutes)\b", re.I)
SCHOOL_BOARDS = ("School Committee", "Board of Education", "School Board")

# Colors in CivicPlus's own stylesheets, the same on every CivicPlus site (its link blue, its error
# red), so not the city's. A city's colors are those its stylesheets use at least MIN_USES times.
CIVICPLUS_COLORS = {"#0098f7", "#ff0000", "#12639d", "#cc3333", "#0b5486", "#fef7cb", "#f3eec3", "#f6d146", "#a7c6e4"}
MIN_USES = 10
# A color is colorful when its channels spread more than COLORFUL, or, for a color darker than DARK (its brightest
# channel), as far relative to its lightness: a dark forest green or navy (#274322, spread 0.13) can't spread as far
# as a bright one, and a slate gray (#3a445d) still doesn't count. Below NEAR_BLACK, only the spread counts: the
# blue-black of a site's text (#1f2937, #0f172a) isn't its brand color.
COLORFUL = 0.16
DARK = 0.4
NEAR_BLACK = 0.25


class BrowserCheck(Exception):
    """A site answered with a browser check instead of its page."""


class Stop(Exception):
    """Something only a person, or a new reader in the engine, can get past."""


class Client(PoliteClient):
    """The engine's polite client, which also stops at a browser check and counts the connections
    the server dropped (a slower pace in the town's config helps a site that drops them)."""

    def __init__(self, delay: float = 2.0):
        super().__init__(states.USER_AGENT, delay=delay, timeout=60.0)
        self.resets = 0
        self.session.hooks["response"].append(self._check)
        get = self.session.get

        def counted(*args, **kwargs):
            try:
                return get(*args, **kwargs)
            except requests.ConnectionError:
                self.resets += 1
                raise

        self.session.get = counted

    @staticmethod
    def _check(response, *args, **kwargs):
        if is_browser_check(response):
            raise BrowserCheck(response.url)


def try_get(client, url: str):
    """The response, or None for a page the site doesn't have (or won't give)."""
    try:
        return client.get(url)
    except FetchError:
        return None


@dataclass
class Answer:
    step: int
    what: str
    answer: str
    source: str


@dataclass
class NewTown:
    name: str
    state: str
    url: str
    today: date = field(default_factory=date.today)
    answers: list[Answer] = field(default_factory=list)
    # What was found, for the config: each step's results.
    site: dict = field(default_factory=dict)
    codes: dict = field(default_factory=dict)
    wards: dict = field(default_factory=dict)
    template: dict = field(default_factory=dict)
    # The network's layers for the town's state, merged: what its config leaves out.
    inherited: dict = field(default_factory=dict)
    network: Path | None = None
    checks: list[dict] = field(default_factory=list)
    # Left for a person in the config, each a "To fill in" comment there.
    todo: list[tuple[int, str]] = field(default_factory=list)
    # Left for a person, outside the config.
    notes: list[tuple[int, str]] = field(default_factory=list)
    stopped: str | None = None
    # The governing body chosen when the listings don't make it clear ("": none), and how to ask a person
    # (input(), when the helper runs at a terminal): choose_governing_body().
    governing: str | None = None
    ask: Callable[[str], str] | None = field(default=None, repr=False, compare=False)
    # The school district's website, when given (--school-site); else the one the city's homepage links.
    school_url: str | None = None

    @property
    def slug(self) -> str:
        """The config's name: 'beverly', 'south-kingstown'."""
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-")

    @property
    def folder(self) -> str:
        return f"{self.slug}-{self.state.lower()}"

    @property
    def state_name(self) -> str:
        return STATES[self.state].name

    @property
    def kind(self) -> str:
        """'city' or 'town', as the Census Bureau names the place."""
        return self.codes.get("kind", "city")

    def found(self, step: int, what: str, answer, source: str) -> None:
        self.answers.append(Answer(step, what, str(answer), source))

    def note(self, step: int, text: str) -> None:
        self.notes.append((step, text))


# ---- Step 1: what the city uses ---------------------------------------------------------

def calendar_names(page: str) -> dict[str, str]:
    """A CivicPlus calendar page's calendars, by id: the boxes to pick which calendars to show, on the
    older calendar's page or the newer one's."""
    found = re.findall(r'<label for="chkCalendarID_(\d+)">\s*<input[^>]*>\s*([^<]+?)\s*</label>', page)
    return {cid: civicplus.clean_text(name) for cid, name in found} or civicplus.calendar_names(page)


def civicclerk_name(page: str, town: NewTown) -> str:
    """The city's CivicClerk name: the portal its site links, or the usual <city><state> ('nashuanh')."""
    linked = re.search(r"https?://([a-z0-9-]+)\.portal\.civicclerk\.com", page, re.I)
    return linked.group(1).lower() if linked else re.sub(r"[^a-z]", "", town.name.lower()) + town.state.lower()


def legistar_name(page: str, town: NewTown) -> str:
    """The city's Legistar client name: the Legistar site its pages link, or the usual <city><state> ('somervillema')."""
    linked = re.search(r"https?://([a-z0-9-]+)\.legistar\.com", page, re.I)
    return linked.group(1).lower() if linked else re.sub(r"[^a-z]", "", town.name.lower()) + town.state.lower()


def primegov_name(page: str, town: NewTown) -> str:
    """The city's PrimeGov name: the portal its pages link, or the usual <city><state> ('worcesterma')."""
    linked = re.search(r"https?://([a-z0-9-]+)\.primegov\.com", page, re.I)
    return linked.group(1).lower() if linked else re.sub(r"[^a-z]", "", town.name.lower()) + town.state.lower()


def find_platform(town: NewTown, client) -> None:
    """Step 1: the city's meeting platforms, read from its own pages."""
    try:
        home = client.get(town.url)
    except FetchError as e:
        what = "answered with an error" if e.status else "didn't answer"
        raise Stop(f"The city's homepage {what} ({e}), so nothing on its site was read.") from e
    page = home.text
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    title = " ".join(html.unescape(title.group(1)).split())[:100] if title else ""
    # What the homepage answered, so a report that stops at step 1 shows the site was reached.
    town.found(1, "Homepage", f"HTTP {home.status_code}, {len(page):,} characters"
               + (f", titled \"{title}\"" if title else ", no title"), home.url or town.url)
    parts = urlsplit(home.url)
    base = f"{parts.scheme}://{parts.netloc}"
    site = town.site
    site.update(base_url=base, home=page, platforms=[])
    on_revize = revize.site_of(page)
    if on_revize:
        site["platforms"].append("Revize")
        town.found(1, "Website", f"Revize (the homepage names its webspace, {on_revize['webspace']}, on "
                   f"{on_revize['server'] or 'a server it does not name'}): webspace and server for "
                   "[revize_calendar_meetings]", town.url)
        find_revize(town, client, page, home.url or town.url, on_revize)
    if re.search(r"civicplus", page, re.I):
        site["platforms"].append("CivicPlus")
        town.found(1, "Website", "CivicPlus (the homepage names it)", town.url)
        listing = try_get(client, agendacenter.search_url(base, town.today - timedelta(days=365), town.today + timedelta(days=60)))
        rows = agendacenter.parse_listing(listing.text, base) if listing is not None else []
        if rows:
            site["agenda_center"] = rows
            town.found(1, "Agenda Center", f"{len(rows)} agendas in the last year, under {len({r['category'] for r in rows})} "
                       "categories", f"{base}/AgendaCenter")
        archive = try_get(client, f"{base}/Archive.aspx")
        collections = civicplus.parse_archive_index(archive.text, base) if archive is not None else []
        if collections:
            site["archive"] = collections
            town.found(1, "Archive Center", ", ".join(c["name"] for c in collections), f"{base}/Archive.aspx")
        calendar = try_get(client, f"{base}/Calendar.aspx")
        names = calendar_names(calendar.text) if calendar is not None else {}
        if names:
            site["calendars"] = read_calendars(client, base, names, town.today)
            choose_calendars(town)
            listed = "; ".join(f"{c['name']} ({c['meetings']} meetings of {c['events']} events"
                               + (", read" if c["chosen"] else "") + ")" for c in site["calendars"])
            town.found(1, "City calendars, three months back and three ahead", listed, f"{base}/Calendar.aspx")
    name = civicclerk_name(page, town)
    api_url, portal_url = f"https://{name}.api.civicclerk.com/v1", f"https://{name}.portal.civicclerk.com"
    events = read_civicclerk(client, api_url, town.today)
    if events:
        site["civicclerk"] = {"api_url": api_url, "portal_url": portal_url, "events": events}
        town.found(1, "CivicClerk portal", f"{len(events)} meetings in the last year", portal_url)
    client_name = legistar_name(page, town)
    events = read_legistar(client, legistar.api_url(client_name), town.today)
    if events:
        site["legistar"] = {"client": client_name, "events": events}
        bodies = len({e.get("EventBodyName") for e in events})
        town.found(1, "Legistar", f"{len(events)} meetings in the last year, of {bodies} bodies",
                   legistar.site_url(client_name))
    client_name = primegov_name(page, town)
    meetings = read_primegov(client, client_name, town.today)
    if meetings:
        site["primegov"] = {"client": client_name, "meetings": meetings}
        town.found(1, "PrimeGov portal", f"{len(meetings)} meetings in the last year, of "
                   f"{len({parse_name(m.get('title') or '')['body'] for m in meetings})} boards", primegov.portal_url(client_name))
    if proudcity.MARK in page:
        site["platforms"].append("ProudCity")
        titles = read_proudcity(client, base, town.today)
        if titles:
            site["proudcity"] = {"site_url": base, "titles": titles}
            town.found(1, "ProudCity meetings", f"{len(titles)} meeting posts in the last year, every board's that posts "
                       "there", proudcity.page_url({"site_url": base}))
        else:
            town.note(1, f"{base} is a ProudCity site, but its REST API listed no meetings (/wp-json/{proudcity.ROUTE}).")
    # A ProudCity site is WordPress too, with meetings of its own (above).
    if WORDPRESS.search(page) and proudcity.MARK not in page:
        found = read_tribe(client, base)
        named = [name for name, _ in found["categories"] if BOARD_WORD.search(name)] if found else []
        if named:
            site["platforms"].append("WordPress with The Events Calendar")
            site["wordpress"] = found
            town.found(1, "The Events Calendar (WordPress)", f"{len(found['categories'])} event categories, {len(named)} "
                       "naming a kind of body" + ("; and a document library (public-documents)" if found["library"] else ""),
                       tribe.page_url({"site_url": base}))
        elif found:
            # A calendar of community events only: not where the city's boards post their meetings.
            town.note(1, f"{base} has The Events Calendar, but none of its {len(found['categories'])} categories names a "
                      "kind of body, so it isn't taken for the city's meetings.")
    find_laserfiche(town, client, page, home.url or town.url)
    if re.search(civiclive.MARK, page, re.I):
        site["platforms"].append("CivicLive")
        find_civiclive(town, client, page, home.url or town.url)
    if govoffice.is_govoffice(page):
        site["platforms"].append("GovOffice")
        find_govoffice(town, client, page, home.url or town.url)
    find_opengov(town, client)
    own = any(k in site for k in ("agenda_center", "civicclerk", "legistar", "primegov", "proudcity", "wordpress", "laserfiche",
                                  "revize", "revize_calendar", "civiclive", "govoffice")) or any(c["chosen"] for c in site.get("calendars", []))
    if not own and "opengov" in site:
        # The state's portal alone is enough to go on with; a platform of the town's own that the helper doesn't set
        # up is said, for a person to add beside it.
        by_hand = [n for n, mark in BY_HAND.items() if re.search(mark, page, re.I)]
        others = [n for n, mark in OTHER_PLATFORMS.items() if re.search(mark, page, re.I)]
        if by_hand:
            town.note(1, f"{town.url} also has {', '.join(by_hand)}, which the engine reads but the helper doesn't set "
                      "up: add its table by hand from that town's config, beside [opengov_meetings].")
        if others:
            town.note(1, f"{town.url} also has its meetings on {', '.join(others)}, which the engine doesn't read: "
                      "only the Open Meetings portal's are read.")
    elif not own:
        by_hand = [n for n, mark in BY_HAND.items() if re.search(mark, page, re.I)]
        if by_hand:
            raise Stop(f"{town.url} has {', '.join(by_hand)}. The engine reads it, but the helper doesn't set it up: "
                       "write its table by hand from that town's config.")
        others = [n for n, mark in OTHER_PLATFORMS.items() if re.search(mark, page, re.I)]
        what = (f"its meetings on {', '.join(others)}" if others
                else "no Agenda Center, city calendar of meetings, CivicClerk or PrimeGov portal, or Legistar system")
        raise Stop(f"{town.url} has {what}. The engine needs a reader for it first: that's its own piece of work "
                   "(ADDING-A-TOWN.md, step 1).")


# A Rhode Island town's bodies on the state's Open Meetings portal, read by its name as their prefix: its upcoming
# meetings' feed (which names each body) and its completed meetings' of the last OPENGOV_DAYS (which doesn't).
OPENGOV_DAYS = 60


def find_opengov(town: NewTown, client) -> None:
    """A Rhode Island town's public bodies on the Secretary of State's Open Meetings portal, where every public body
    files its notices, agendas and minutes (pipeline/opengov.py): its upcoming and recently completed meetings,
    read by the town's name as their bodies' prefix. town.site["opengov"] is {"prefix", "meetings": the count, "bodies":
    {portal name: board, as every_body names it}} where it lists any; the config reads every body under the prefix
    ([opengov_meetings] every_body), so nothing is left to map. A town in another state, or one the portal lists
    nothing for, isn't asked or gets a note."""
    if town.state != "RI":
        return
    prefix = town.name
    window = (town.today - timedelta(days=OPENGOV_DAYS), town.today)
    items: dict[int, dict] = {}
    try:
        for feed, span in (("upcoming", None), *(("completed", w) for w in opengov.windows("completed", town.today,
                                                                                            back=OPENGOV_DAYS))):
            for item in opengov.parse_feed(client.get(opengov.feed_url(feed, prefix, span)).text):
                if span is None or window[0].isoformat() <= item["date"] <= window[1].isoformat():
                    items.setdefault(item["id"], item)
    except (FetchError, ValueError) as e:
        town.note(1, f"The Open Meetings portal couldn't be read for {prefix} ({e}): add [opengov_meetings] by hand.")
        return
    except BrowserCheck as e:
        # The state's server, not the town's: said, never worked around, and the town's own platform still read.
        town.note(1, f"The Open Meetings portal answered with a browser check ({e}): add [opengov_meetings] by hand "
                  "once it lets the helper in.")
        return
    # A body the feeds name that isn't under the prefix as a word ("Newportville") isn't the town's.
    items = {i: item for i, item in items.items() if not item.get("name") or opengov.under(item["name"], prefix)}
    if not items:
        town.note(1, f"The Open Meetings portal lists no meetings of bodies named for {prefix} in the last "
                  f"{OPENGOV_DAYS} days or ahead.")
        return
    names = Counter(i["name"] for i in items.values() if i.get("name") and opengov.under(i["name"], prefix))
    bodies = {name: opengov.board_name(name, [prefix]) for name in sorted(names)}
    town.site["opengov"] = {"prefix": prefix, "meetings": len(items), "bodies": bodies}
    town.found(1, "Open Meetings portal", f"{len(items)} meetings of bodies named for {prefix}, the last "
               f"{OPENGOV_DAYS} days and ahead; upcoming: " + (", ".join(f"{n} ({names[n]})" for n in bodies) or "none"),
               opengov.DASHBOARD)


# GovOffice pages of agendas or minutes read to see the site's files are dated: at most GOVOFFICE_PAGES.
GOVOFFICE_PAGES = 3


def find_govoffice(town: NewTown, client, page: str, page_url: str) -> None:
    """A GovOffice site's (Catalis's) pages of boards' agendas and minutes, from its menu (pipeline/govoffice.py
    document_pages(), from January of last year on); up to GOVOFFICE_PAGES of them read, to see their files are an
    agenda or minutes with a date. town.site["govoffice"] = {"site_url", "pages": [{"url", "name", "board", "kind"}],
    "dated": the files read that are}, where the menu has such pages and a file read is dated."""
    base = f"{urlsplit(page_url).scheme}://{urlsplit(page_url).netloc}"
    since = date(town.today.year - 1, 1, 1).isoformat()
    pages = govoffice.document_pages(govoffice.menu(page, page_url), since)
    if not pages:
        town.note(1, f"{base} is a GovOffice site, but its menu names no page of agendas or minutes.")
        return
    dated = 0
    for found in pages[:GOVOFFICE_PAGES]:
        listed = try_get(client, found["url"])
        if listed is None:
            continue
        files = govoffice.attachments(listed.text, found["url"])
        # A section page lists its items ("2026 Agendas"), whose pages have the files: the first is read.
        item = next((i for i in govoffice.items(listed.text, found["url"])
                     if not files and govoffice.follows(i["name"], since)), None)
        if item and (listed := try_get(client, item["url"])) is not None:
            files = govoffice.attachments(listed.text, item["url"])
        for file in files:
            dated += govoffice.document(file["label"], file["url"], found["kind"], town.today) is not None
    if not dated:
        town.note(1, f"{base} is a GovOffice site; its menu names {len(pages)} pages of agendas or minutes, but the "
                  f"first {min(len(pages), GOVOFFICE_PAGES)} list no dated agenda or minutes.")
        return
    town.site["govoffice"] = {"site_url": base, "pages": pages, "dated": dated}
    town.found(1, "GovOffice website", f"{len(pages)} pages of agendas or minutes, of "
               f"{len({p['board'] for p in pages if p['board']})} boards; {dated} dated files on the first "
               f"{min(len(pages), GOVOFFICE_PAGES)}", base)


# A CivicLive homepage's link to the page that lists the boards, by its label: "Municipal Meetings" before "Agendas &
# Minutes" before "Boards & Commissions". At most CIVICLIVE_PAGES of each are read, and the first that links at least
# CIVICLIVE_BOARDS pages below it with a document library is taken.
CIVICLIVE_LINKS = (r"\bmeetings?\b", r"\b(?:agendas?|minutes)\b", r"\bboards?\b")
CIVICLIVE_PAGES = 3
CIVICLIVE_BOARDS = 2
# How many of a candidate's pages are read to see whether it lists boards (CIVICLIVE_BOARDS with a library): only
# the page taken has every one read, so a town costs at most 3 * CIVICLIVE_PAGES * (1 + CIVICLIVE_SAMPLE) requests
# besides its boards' pages.
CIVICLIVE_SAMPLE = 5


def find_civiclive(town: NewTown, client, page: str, page_url: str) -> None:
    """A CivicLive website's page that lists the boards ([civiclive_meetings] index_url), from the homepage's links,
    and each board's page read for its document library: those with none go in `exclude`."""
    host = urlsplit(page_url).hostname
    links = [link for link in links_in(page, page_url) if urlsplit(link["url"]).hostname == host and link["text"]]
    tried = []
    for pattern in CIVICLIVE_LINKS:
        candidates = []
        for link in links:
            url = link["url"].split("#")[0].rstrip("/")
            if url not in tried and url not in candidates and re.search(pattern, link["text"], re.I):
                candidates.append(url)
        for url in candidates[:CIVICLIVE_PAGES]:
            tried.append(url)
            listing = try_get(client, url)
            # The list's own address, after a redirect (a link to the site's page by its number).
            url = (getattr(listing, "url", None) or url) if listing is not None else url
            boards = civiclive.boards(listing.text, url) if listing is not None else []
            if len(boards) < CIVICLIVE_BOARDS:
                continue
            libraries = {}

            def has_library(board: dict) -> bool | None:
                """Whether a board's page has a library: None for a page that didn't answer."""
                if board["url"] not in libraries:
                    found = try_get(client, board["url"])
                    libraries[board["url"]] = None if found is None else bool(contentitems.library(found.text))
                return libraries[board["url"]]

            if sum(bool(has_library(b)) for b in boards[:CIVICLIVE_SAMPLE]) < min(CIVICLIVE_BOARDS, len(boards)):
                continue
            # A page that didn't answer isn't left out: the reader reports it.
            without = [b["name"] for b in boards if has_library(b) is False]
            town.site["civiclive"] = {"index_url": url, "boards": [b["name"] for b in boards], "exclude": without}
            town.found(1, "CivicLive boards' pages", f"{len(boards)} pages listed, {len(boards) - len(without)} with a "
                       "document library", url)
            return
    town.note(1, f"{page_url} is a CivicLive site, but none of the pages its homepage links as meetings' lists other "
              "pages below it" + (f" ({', '.join(tried)})" if tried else "") + ": [civiclive_meetings] needs its "
              "index_url by hand.")


# The most of a Revize site's pages the helper looks at for its boards' pages (revize.find_boards()), a bound on its
# requests, not a count of boards: what's left is reported, and the reader's runs look at it (index).
REVIZE_PAGES = 300


def find_revize(town: NewTown, client, page: str, page_url: str, found: dict) -> None:
    """A Revize site's boards' pages and calendars of meetings (site["revize"], site["revize_calendar"]).

    Its boards' pages: the homepage's links to the site's lists ("Agendas & Minutes", "Boards & Commissions"), each a
    board's page itself (carrying the agendas_minutes module) or a list, whose text and menu link the boards' pages and
    lists of more (revize.find_boards()). The lists that led to a board are the config's `index`, which each run reads
    for a board's page the city adds later.

    Its calendar: the one JSON request (revize.calendar_url()), its events counted by calendar over the last year and
    the next two months, and those of each calendar that read as meetings (MEETING, or a word for a public body)."""
    base = town.site["base_url"]
    pages: dict[str, str | None] = {}

    def fetch(url: str, listed: bool = True) -> str | None:
        if url not in pages:
            response = try_get(client, url)
            pages[url] = response.text if response is not None else None
        return pages[url]

    boards: dict[str, str] = {}
    indexes, known, waiting = [], {}, 0
    for link in revize.index_links(page, page_url, base):
        listed = fetch(link["url"])
        if listed is None:
            continue
        if revize.has_module(listed):
            boards.setdefault(link["url"], revize.board_name(listed, link["url"], link["text"]))
            continue
        before = set(boards)
        result = revize.find_boards(fetch, [link["url"]], base, known, town.today.isoformat(),
                                    max(0, REVIZE_PAGES - len(pages)))
        waiting += result["waiting"]
        for url, name in result["boards"].items():
            boards.setdefault(url, name)
        if set(boards) - before:
            indexes.append(link["url"])
    if waiting:
        town.note(1, f"{waiting} pages the site's lists of boards link weren't looked at (the helper looks at "
                  f"{REVIZE_PAGES}): the reader's runs look at them, and read any board's page among them (index).")
    if boards:
        named: dict[str, str] = {}
        for url, name in boards.items():
            if name in named:
                town.note(1, f"Two of the {town.kind}'s boards' pages are named {name!r}: {named[name]} and {url}; the "
                          "second is left out of [revize_meetings] boards.")
                continue
            named[name] = url
        town.site["revize"] = {"site_url": base, "boards": named, "index": indexes}
        town.found(1, "Agendas & Minutes pages", f"{len(named)} boards' pages, from "
                   + ", ".join(indexes or [page_url]), indexes[0] if indexes else page_url)
    if not found.get("server"):
        return
    settings = {"site_url": base, **found}
    response = try_get(client, revize.calendar_url(settings))
    try:
        items = response.json() if response is not None else []
    except ValueError:
        items = []
    start, end = (town.today - timedelta(days=365)).isoformat(), (town.today + timedelta(days=60)).isoformat()
    calendars: dict[str, dict] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not (start <= str(item.get("start") or "")[:10] <= end):
            continue
        name = " ".join(str(item.get("primary_calendar_name") or "").split())
        title = revize.event_name(" ".join(html.unescape(str(item.get("title") or "")).split()))
        if not name or not title:
            continue
        cal = calendars.setdefault(name, {"name": name, "events": 0, "meetings": 0, "titles": Counter()})
        cal["events"] += 1
        if re.search(MEETING, title, re.I) or BOARD_WORD.search(title):
            cal["meetings"] += 1
            # The body its title names ("City Council" for "Special City Council Meeting - AMENDED").
            cal["titles"][" ".join(dates.without_dates(parse_name(title)["body"]).split())] += 1
    listed = sorted(calendars.values(), key=lambda c: -c["events"])
    chosen = [c for c in listed if c["meetings"] >= MIN_MEETINGS and c["meetings"] * 2 >= c["events"]]
    if not chosen:
        if listed:
            town.note(1, f"The {town.kind}'s Revize calendar has no calendar whose events are mostly meetings: "
                      + "; ".join(f"{c['name']} ({c['meetings']} meetings of {c['events']} events)" for c in listed) + ".")
        return
    town.site["revize_calendar"] = {"site_url": base, **found, "calendars": listed, "chosen": [c["name"] for c in chosen]}
    town.found(1, "Revize calendar, the last year and two months ahead",
               "; ".join(f"{c['name']} ({c['meetings']} meetings of {c['events']} events"
                         + (", read" if c in chosen else "") + ")" for c in listed), revize.calendar_url(settings))


def read_calendars(client, base: str, names: dict[str, str], today: date) -> list[dict]:
    """Each of the city's calendars, with its events of the last three months, this month, and the
    next two: how many there were, and the titles of those that are meetings. A board's calendar
    can be empty for months ahead (Waltham's Zoning Board of Appeals in October), so the months
    behind count too."""
    counts = {cid: Counter() for cid in names}
    titles = {cid: [] for cid in names}
    month = (today.replace(day=1) - timedelta(days=80)).replace(day=1)
    for _ in range(CALENDAR_MONTHS):
        response = try_get(client, civicplus.list_url(base, month))
        for e in civicplus.parse_list(response.text, base) if response is not None else []:
            if e["calendar_id"] in counts:
                counts[e["calendar_id"]]["events"] += 1
                if BOARD_WORD.search(e["raw_title"]) or re.search(MEETING, e["raw_title"], re.I):
                    titles[e["calendar_id"]].append(e["raw_title"])
        month = (month + timedelta(days=32)).replace(day=1)
    return [{"id": cid, "name": name, "events": counts[cid]["events"], "meetings": len(titles[cid]),
             "titles": titles[cid]} for cid, name in names.items()]


# How many titles boards_only keeps the config's comment names, for a person to check.
KEPT_LISTED = 12
# BOARD_WORD's words that a community event's title has too.
LOOSE = re.compile(r"\b(?:teams?|districts?|trusts?)\b", re.I)


def loose_only(title: str) -> bool:
    """Whether a title has a word for a public body only among LOOSE's ("Green Team Cleanup")."""
    return bool(LOOSE.search(title)) and not BOARD_WORD.search(LOOSE.sub(" ", title))


def choose_calendars(town: NewTown) -> None:
    """The calendars the config reads, each with at least MIN_MEETINGS meetings: those whose events are
    mostly meetings, and those with meetings
    of a board the city lists elsewhere (its governing body, school board, or an Agenda Center
    category) among other events, as Waltham's Main Calendar has its School Committee's among
    community events. Such a calendar is "mixed": the config keeps only titles naming a board."""
    known = [words(b).strip() for b in [*GOVERNING, *SCHOOL_BOARDS, *categories(town),
                                        *map(agendacenter.natural_name, categories(town))]]
    for cal in town.site.get("calendars", []):
        boards = [t for t in cal["titles"] if any(f" {k} " in words(t) for k in known)]
        cal["mixed"] = bool(boards) and cal["meetings"] * 2 < cal["events"]
        cal["chosen"] = cal["meetings"] >= MIN_MEETINGS and (cal["meetings"] * 2 >= cal["events"] or cal["mixed"])


def read_civicclerk(client, api_url: str, today: date, pages: int = 20) -> list[dict]:
    """The portal's events of the last year (up to `pages` pages), or none if the city has no portal."""
    url, events = civicclerk.events_url(api_url, today - timedelta(days=365)), []
    for _ in range(pages):
        try:
            data = client.get(url).json()
        except (FetchError, ValueError):
            break
        events += [e for e in data.get("value", []) if not e.get("isDeleted")]
        url = civicclerk.next_page(data)
        if not url:
            break
    return events


def read_legistar(client, api: str, today: date, pages: int = 5) -> list[dict]:
    """The Legistar system's meetings of the last year, or none if the city doesn't publish its API."""
    events = []
    for page in range(pages):
        try:
            data = client.get(legistar.events_url(api, today - timedelta(days=365), page * legistar.PAGE)).json()
        except (FetchError, ValueError):
            break
        if not isinstance(data, list):
            break
        events += data
        if len(data) < legistar.PAGE:
            break
    return events


def read_primegov(client, name: str, today: date) -> list[dict]:
    """The portal's meetings of the last year (this year's and last year's archive, and those ahead), or
    none if the city has no portal."""
    since = (today - timedelta(days=365)).isoformat()
    found = []
    for url in (primegov.archived_url(name, today.year - 1), primegov.archived_url(name, today.year), primegov.upcoming_url(name)):
        try:
            data = client.get(url).json()
        except (FetchError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        found += [m for m in data if (m.get("dateTime") or "")[:10] >= since]
    return found


def find_laserfiche(town: NewTown, client, page: str, page_url: str) -> None:
    """A Laserfiche repository the homepage links, or one of the pages it links for agendas or minutes (Rockport's
    Agendas page): its newest filed minutes and agendas, by the portal's search, and whether the portal gives a
    file for download or answers with a browser check (as portal.laserfiche.com does), never worked around."""
    found = laserfiche.links_on(page)
    if not found:
        host = urlsplit(page_url).hostname
        # By its label, or by its address where its label isn't text (a CivicPlus homepage's button:
        # /129/Agendas-Minutes).
        linked = [link["url"] for link in links_in(page, page_url) if urlsplit(link["url"]).hostname == host
                  and (AGENDAS_LINK.search(link["text"]) or AGENDAS_LINK.search(urlsplit(link["url"]).path.replace("-", " ")))]
        for url in list(dict.fromkeys(linked))[:LASERFICHE_PAGES]:
            response = try_get(client, url)
            if response is not None and (found := laserfiche.links_on(response.text)):
                # Where it leads, if it redirects (/129/Agendas-Minutes to /129/Agendas).
                page, page_url = response.text, getattr(response, "url", None) or url
                break
    if not found:
        return
    portal, repository = found[0]
    settings = {"portal_url": portal, "repository": repository, "page_url": page_url}
    entries = []
    for name in laserfiche.NAMES:
        try:
            listed, _, _ = laserfiche.entries(client.post_json(laserfiche.search_url(settings),
                                                               laserfiche.search_body(settings, name, 0)).json())
        except BrowserCheck:
            town.note(1, f"{page_url} links a Laserfiche repository ({repository} on {portal}), but its search answered "
                      "with a browser check; never work around it.")
            return
        except (FetchError, ValueError) as e:
            town.note(1, f"{page_url} links a Laserfiche repository ({repository} on {portal}), but its search didn't "
                      f"answer ({e}).")
            return
        entries += listed
    named = [e for e in entries if laserfiche.kind_of(laserfiche.plain(e["name"])) and dates.find_date(laserfiche.plain(e["name"]))]
    if not named:
        town.note(1, f"{page_url} links a Laserfiche repository ({repository} on {portal}), but its search found no "
                  "agendas or minutes named with their meeting's date.")
        return
    # One PDF asked for: a browser check says to set download = false; a PDF, that it isn't needed; anything else
    # (a sign-in page, an error), that the helper couldn't tell.
    pdf = next((e for e in named if e["extension"] == "pdf"), None)
    checked = None
    if pdf:
        try:
            response = client.get(laserfiche.file_url(settings, pdf["id"]))
            checked = True if is_browser_check(response) else False if response.content.startswith(b"%PDF") else None
        except BrowserCheck:
            checked = True
        except FetchError:
            checked = None
    # The page linking the repository may post the same files on the town's own site (Rockport's agendas).
    on_page = laserfiche.copies(page, page_url)
    copied = sum(1 for e in named if laserfiche.copy_of(e["name"], on_page))
    town.site["laserfiche"] = {**settings, "names": [e["name"] for e in named], "browser_check": checked,
                               "copies": copied}
    town.found(1, "Laserfiche repository", f"{len(named)} of the newest agendas and minutes named with their meeting's "
               f"date, the newest filed {max(e['created'] for e in named)[:10]}"
               + ("; a file asked for answered with a browser check" if checked else "")
               + (f"; {copied} of them also posted on this page, on its own website" if copied else ""), page_url)


def laserfiche_bodies(names: list[str], town: str, least: int = MIN_MEETINGS, most: int = 40) -> list[tuple[str, int]]:
    """The boards a Laserfiche repository's agendas and minutes name, by how many entries name each, with their
    date, time, kind and the town's name taken off ("Meeting Minutes Rockport Affordable Housing Trust 10-14-2026
    (PDF)" -> "Affordable Housing Trust"): those of at least `least` entries, at most `most` of them."""
    counts: Counter = Counter()
    for name in names:
        board = re.sub(rf"^{re.escape(town)}\s+", "", laserfiche.board_words(name), flags=re.I).strip(" ,-–:")
        if board:
            counts[board] += 1
    return [(name, n) for name, n in counts.most_common(most) if n >= least]


def read_proudcity(client, base: str, today: date) -> list[str]:
    """The titles of a ProudCity site's meeting posts of the last year, from its REST API; none if it doesn't answer."""
    try:
        posts = wordpress.read_all(client, base, proudcity.ROUTE, {"after": f"{today - timedelta(days=365)}T00:00:00"},
                                   fields=("title",), max_pages=20)
    except FetchError:
        return []
    return [wordpress.rendered(p.get("title")) for p in posts]


def read_tribe(client, base: str) -> dict | None:
    """A WordPress site's The Events Calendar, if /wp-json/ lists its namespace: its event categories, each with
    its count of events, most first, and whether the site has a document library's post type (public-documents,
    pipeline/wpdocs.py). None if it hasn't the plugin, or its REST API doesn't answer."""
    index = try_get(client, f"{base}/wp-json/")
    try:
        data = json.loads(index.text) if index is not None else {}
    except ValueError:
        return None
    if not isinstance(data, dict) or tribe.NAMESPACE not in data.get("namespaces", []):
        return None
    try:
        found = wordpress.read_all(client, base, tribe.CATEGORIES_ROUTE, {"per_page": tribe.PER_PAGE}, key="categories",
                                   max_pages=10)
    except FetchError:
        found = []
    counts = Counter()
    for category in found:
        counts[wordpress.rendered(category.get("name"))] += int(category.get("count") or 0)
    counts.pop("", None)
    return {"site_url": base, "categories": counts.most_common(),
            "library": f"/{wpdocs.ROUTE}" in (data.get("routes") or {})}


def proudcity_bodies(titles: list[str], town: str, least: int = MIN_MEETINGS, most: int = 40) -> list[tuple[str, int]]:
    """The names a ProudCity site's meeting titles begin with, by how many posts have each, with their date,
    status, "Meeting" and the town's name taken off ("Holyoke City Council Meeting September 15, 2026" ->
    "City Council"): those of at least `least` posts, at most `most` of them."""
    counts: Counter = Counter()
    for title in titles:
        name = parse_name(dates.without_dates(title))["body"]
        name = re.sub(rf"^{re.escape(town)}\s+", "", name.strip(" ,-–:"), flags=re.I).strip(" ,-–:")
        if name:
            counts[name] += 1
    return [(name, n) for name, n in counts.most_common(most) if n >= least]


def categories(town: NewTown) -> Counter:
    """The boards the platforms list meetings under: the Agenda Center's categories, the portal's. A portal
    that files meetings under a catch-all category ("General", Springfield's) gives instead the boards those
    meetings' names name, each named at least twice."""
    found = Counter(r["category"] for r in town.site.get("agenda_center", []))
    named = Counter()
    for e in town.site.get("civicclerk", {}).get("events", []):
        category = (e.get("categoryName") or e.get("eventCategoryName") or "").strip()
        if category.lower() in CATCH_ALL:
            named[parse_name(e.get("eventName") or "")["body"]] += 1
        else:
            found[category] += 1
    found.update({name: n for name, n in named.items() if n >= 2})
    found.update(Counter((e.get("EventBodyName") or "").strip() for e in town.site.get("legistar", {}).get("events", [])))
    found.update(Counter(parse_name(m.get("title") or "")["body"] for m in town.site.get("primegov", {}).get("meetings", [])))
    found.pop("", None)
    return found


def governing_body(town: NewTown) -> str | None:
    """The board the listings name that is the governing body: the one chosen (choose_governing_body()), or
    else the one board name that clearly is one (governing_check.clear_governing_body())."""
    if town.governing is not None:
        return town.governing or None
    return governing_check.clear_governing_body(categories(town), town.name)


def default_governing_body(town: NewTown) -> str:
    """The config's governing body where the listings don't give one: the place's usual name for it."""
    return "Town Council" if town.kind == "town" else "City Council"


# Boards offered when no one board is clearly the governing body.
GOVERNING_CHOICES = 5


def choose_governing_body(town: NewTown) -> None:
    """The governing body, when the listings' board names don't make it clear (none or several of them is one, by
    governing_check's general terms): asked of the person running the helper (town.ask), from the boards most
    like one; no answer keeps the place's default (default_governing_body()). Without anyone to ask, the report
    says so."""
    found = categories(town)
    if not found or governing_check.clear_governing_body(found, town.name):
        return
    choices = [c["board"] for c in governing_check.closest(governing_check.DEFAULT, found, town.name, GOVERNING_CHOICES)]
    default = default_governing_body(town)
    if town.ask is None:
        town.note(5, "No one board in the listings is clearly the governing body, so [meetings] governing_body is "
                  f"the default, {default}; the boards most like one: {', '.join(choices)}. Set it to the "
                  "governing body's name as its meetings are listed, or no meeting leads the home page.")
        return
    lines = ["No one board in the listings is clearly the governing body. Which is it?"]
    lines += [f"  {i}. {name} ({found[name]} listed)" for i, name in enumerate(choices, 1)]
    answer = town.ask("\n".join(lines) + f"\nNumber, or Enter to keep the default, {default}: ").strip()
    if answer.isdigit() and 1 <= int(answer) <= len(choices):
        town.governing = choices[int(answer) - 1]
        town.found(5, "Governing body", town.governing, "chosen when the helper asked, from the listings' boards")
    else:
        town.governing = ""


def school_board(town: NewTown) -> str | None:
    return next((c for c in categories(town) if any(b.lower() in c.lower() for b in SCHOOL_BOARDS)), None)


def minutes_files(town: NewTown) -> list[dict]:
    """Minutes posted for meetings in the last year, newest first: date, board, and address."""
    site, since = town.site, (town.today - timedelta(days=365)).isoformat()
    found = [{"date": r["date"], "board": r["category"], "url": r["minutes_url"]}
             for r in site.get("agenda_center", []) if r["minutes_url"] and r["date"] >= since]
    for e in site.get("civicclerk", {}).get("events", []):
        files = civicclerk.documents(e, site["civicclerk"]["api_url"])
        if "minutes_url" in files and e["startDateTime"][:10] >= since:
            found.append({"date": e["startDateTime"][:10], "board": e.get("categoryName") or e.get("eventName", ""),
                          "url": files["minutes_url"]})
    for e in site.get("legistar", {}).get("events", []):
        if e.get("EventMinutesFile") and (e.get("EventDate") or "")[:10] >= since:
            found.append({"date": e["EventDate"][:10], "board": e.get("EventBodyName") or "", "url": e["EventMinutesFile"]})
    for m in site.get("primegov", {}).get("meetings", []):
        files = primegov.documents(m, site["primegov"]["client"])
        if "minutes_url" in files and m["dateTime"][:10] >= since:
            found.append({"date": m["dateTime"][:10], "board": parse_name(m.get("title") or "")["body"],
                          "url": files["minutes_url"]})
    if not found:
        for c in site.get("archive", []):
            if civicplus.collection_body(c["name"])[1] == "minutes":
                found += [{"date": i["date"], "board": civicplus.collection_body(c["name"])[0], "url": i["url"]}
                          for i in c["items"] if i["date"] and i["date"] >= since]
    return sorted(found, key=lambda m: m["date"], reverse=True)


def read_pdf(content: bytes) -> tuple[int | None, bool | None, Exception | None]:
    """A PDF's pages, whether its first pages have a text layer (False for a scan), and the error that stopped
    reading it, if one did. pypdf raises many kinds of error on a broken file (its own, ValueError, KeyError,
    RecursionError...), so any is caught: one file isn't worth stopping the helper for."""
    pages = None
    try:
        reader = PdfReader(io.BytesIO(content))
        pages = len(reader.pages)
        return pages, any((page.extract_text() or "").strip() for page in reader.pages[:3]), None
    except Exception as error:
        return pages, None, error


def check_minutes(town: NewTown, client, sample: int = 3) -> None:
    """Download a few of the main board's newest minutes: text, or scans the model transcribes?"""
    files = minutes_files(town)
    if not files:
        town.note(1, "No minutes posted in the last year were found: check where the city posts them.")
        return
    main = governing_body(town)
    chosen = ([m for m in files if main and m["board"].lower() == main.lower()] or files)[:sample]
    read = []
    for m in chosen:
        response = try_get(client, m["url"])
        if response is None:
            town.note(1, f"The minutes at {m['url']} could not be downloaded.")
            continue
        if not response.content.startswith(b"%PDF"):
            read.append({**m, "pdf": False})
            continue
        pages, text, error = read_pdf(response.content)
        if error:
            town.note(1, f"The minutes at {m['url']} could not be read as a PDF ({type(error).__name__}).")
        read.append({**m, "pdf": True, "pages": pages, "text": text})
    town.site["minutes"] = {"count": len(files), "read": read}
    for m in read:
        what = ("not a PDF (minutes as Word files or web pages aren't read)" if not m["pdf"]
                else (f"{m['pages']} pages, " if m["pages"] is not None else "") + ("text" if m["text"] else "a scan" if m["text"] is False else "unreadable"))
        town.found(1, f"Minutes, {m['board']} {m['date']}", what, m["url"])
    scans = [m for m in read if m["pdf"] and m["text"] is False]
    if scans:
        per_file = sum(m["pages"] or 0 for m in scans) / len(scans)
        pages = round(len(files) * len(scans) / len(read) * per_file)
        town.found(1, "Transcription", f"about {pages} pages a year: {len(files)} minutes posted in the last year, "
                   f"{len(scans)} of {len(read)} read were scans, {per_file:.0f} pages each", "the minutes above")
        town.note(1, f"Minutes are scans: the model would transcribe about {pages} pages a year, at a cost every month.")


def find_seeclickfix(town: NewTown, client) -> None:
    """SeeClickFix's places named for the town, and whether the city's site links SeeClickFix."""
    url = f"{SEECLICKFIX_PLACES}?{urlencode({'address': f'{town.name}, {town.state}'})}"
    try:
        places = client.get(url).json().get("places", [])
    except (FetchError, ValueError):
        places = []
    names = {town.name.lower(), f"city of {town.name.lower()}", f"town of {town.name.lower()}"}
    candidates = [p for p in places if p.get("state") == town.state and p.get("name", "").lower() in names]
    linked = re.search(r'https?://(?:www\.)?seeclickfix\.com/[^"\'\s<>]+', town.site.get("home", ""))
    town.site["seeclickfix"] = {"places": candidates, "linked": linked.group(0) if linked else None}
    if candidates:
        town.found(1, "SeeClickFix places", "; ".join(f"{p['name']} (place {p['id']}, {p['html_url']})" for p in candidates), url)
    if linked:
        town.found(1, "SeeClickFix on the city's site", linked.group(0), town.url)


# ---- The school district's website ------------------------------------------------------

# A homepage's link to the town's school district, by its label: "Methuen Public Schools", "School District",
# "School Department", and New England's names for a district shared by towns ("SAU 16", "RSU 21",
# "Supervisory Union"). Only a link to another site is taken: the district's own.
SCHOOL_SITE_LINK = re.compile(
    r"\bpublic\s+schools?\b|\bschool\s+(?:district|department|system|administrative\s+unit)\b|"
    r"\bregional\s+school\s+(?:unit|district)\b|\bsupervisory\s+(?:union|district)\b|"
    r"\b(?:SAU|RSU|MSAD|SAD|AOS)\s*#?\d+\b", re.I)
# Else a link labelled "Schools" and nothing more (Methuen's), which a menu gives the district's site.
SCHOOLS_ONLY = re.compile(r"^\W*(?:our\s+)?schools\W*$", re.I)
# Where a link labelled for the district isn't its site: a social, video or map page, or a file.
NOT_A_SITE = re.compile(r"(?:^|\.)(?:facebook|instagram|twitter|x|linkedin|youtube|youtu|vimeo|flickr|google|"
                        r"goo|bit|tiktok|nextdoor|mass|ct|nh|maine|ri|vermont)\.(?:com|be|gl|ly|gov)$", re.I)
FILE_PATH = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|jpe?g|png|gif|zip)$", re.I)
# A Finalsite site's host, or the name its host's DNS points to (methuenk12maus.finalsite.com,
# clients.finalsitecdn.com): what says a district's site is Finalsite's when all it answers is a browser check.
FINALSITE_HOST = re.compile(r"(?:^|\.)finalsite(?:cdn)?\.(?:com|net)\.?$", re.I)


def site_domain(host: str) -> str:
    """A host's site, its last two names: the town's own subdomains (library.beverlyma.gov) are its site."""
    return ".".join((host or "").lower().rstrip(".").split(".")[-2:])


def school_site_link(page: str, page_url: str) -> str | None:
    """The district's website, from the city homepage's links (SCHOOL_SITE_LINK), or None: a link to another site,
    not a social page or a file."""
    own = site_domain(urlsplit(page_url).hostname or "")
    links = [link for link in links_in(page, page_url) if urlsplit(link["url"]).scheme in ("http", "https")
             and (host := urlsplit(link["url"]).hostname or "") and site_domain(host) != own
             and not NOT_A_SITE.search(host) and not FILE_PATH.search(urlsplit(link["url"]).path)]
    for label in (SCHOOL_SITE_LINK, SCHOOLS_ONLY):
        found = next((link["url"] for link in links if label.search(link["text"])), None)
        if found:
            return found
    return None


def host_names(host: str) -> list[str]:
    """The names DNS gives a host: its canonical name and its aliases (the CNAMEs it passes through)."""
    if not host:
        return []
    try:
        name, aliases, _ = socket.gethostbyname_ex(host)
    except (OSError, UnicodeError):
        return []
    return [name, *aliases]


def on_finalsite(url: str, page: str, names: Callable[[str], list[str]] | None = None) -> bool:
    """Whether a site is Finalsite's: its page's marks (finalsite.SITE_MARK), its host on Finalsite's, or, given a
    lookup, its host's DNS names there. A browser check's page has none of the site's marks, so its names tell."""
    host = urlsplit(url).hostname or ""
    return (bool(re.search(finalsite.SITE_MARK, page or "", re.I)) or bool(FINALSITE_HOST.search(host))
            or (names is not None and any(FINALSITE_HOST.search(n) for n in names(host))))


def find_school_site(town: NewTown, client) -> None:
    """The school district's website (given, or linked from the city's homepage), one address asked for, not
    crawled: whether it reads, or answers with a browser check or a network block, and whether it's Finalsite's.
    Nothing gets past either: it's said so, and the config points to the town's own posting of the school board
    where its listings have one."""
    given = bool(town.school_url)
    url = town.school_url or school_site_link(town.site.get("home", ""), town.site.get("base_url") or town.url)
    if not url:
        town.found(1, "School district's website", "not linked from the homepage, so not checked (--school-site checks it)",
                   town.url)
        return
    page, refused, error = "", None, None
    try:
        response = client.get(url)
        url, page = getattr(response, "url", "") or url, response.text
        refused = "check" if is_browser_check(response) else None
    except BrowserCheck as e:
        # Client's hook, with the address that answered (after any redirect).
        refused, url = "check", str(e) or url
    except http.BrowserCheck as e:
        # The engine's client's own refusal, or a host held back since an earlier one: a network block is one kind.
        refused = "block" if isinstance(e, NetworkBlock) else "check"
    except FetchError as e:
        error = f"could not be read ({e})"
    # DNS only when the page can't say: a check's or block's page has none of the site's marks.
    finalsite_site = on_finalsite(url, page, host_names if refused else None)
    town.site["school_site"] = {"url": url, "refused": refused, "finalsite": finalsite_site}
    platform = "Finalsite" if finalsite_site else "its platform not named"
    source = url if given else f"{url} (the homepage's link to it: confirm it's the district's)"
    what = {"check": "behind a browser check", "block": "refusing automated readers outright"}.get(refused)
    town.found(1, "School district's website", f"{platform}, " + (error or (f"{what}: nothing on it reads" if what else "read")),
               source)
    if not refused:
        return
    board = school_board(town)
    where = (f"the {town.kind}'s own listings post the {board}, which the config reads" if board else
             f"the {town.kind}'s listings don't post the school board, so its meetings are left out until the district "
             "allows Publick's crawler or the clerk posts them")
    town.note(1, f"The school district's website ({url}, {platform}) is {what}; never work around it: {where}.")


# ---- Colors from the city's stylesheets ------------------------------------------------

def _rgb(color: str) -> tuple[float, float, float]:
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def on_white(color: str) -> float:
    """The color's contrast ratio with white (WCAG)."""
    return color_pairs.ratio(color, "#ffffff")


# The colors pick_colors chooses, in turn. Until one is chosen, the pairs it (or a color made from it) takes part
# in aren't checked: they'd be checked against the default in its place, which the town won't use.
PICKED = ("primary", "primary_dark", "accent")


def falls_short(picked: dict, pairs: list, base: dict, chosen: bool = False) -> list:
    """The pairs in site/color-pairs.toml (pipeline/contrast.py) the colors picked so far fall short on, with
    primary_soft made from primary as it's written, as the check would list them; those with a color not picked
    yet are left out, unless chosen (every color is: one not picked keeps the default). base: the stylesheet's
    colors (contrast.stylesheet_colors())."""
    colors = {**picked, **({"primary_soft": tint(picked["primary"])} if "primary" in picked else {})}
    waiting = [] if chosen else [n for n in PICKED if n not in picked] + ([] if "primary" in picked else ["primary_soft"])
    waiting += [shade for shade, source in color_pairs.SHADE_SOURCES.items() if source in waiting]
    skip = {f"--{n.replace('_', '-')}" for n in waiting}
    town = color_pairs.palette({"site": {"colors": colors}}, base)
    return [p for p in color_pairs.check("new town", town, pairs) if not {p.pair.text, p.pair.on} & skip]


def passing(name: str, color: str, picked: dict, pairs: list, base: dict) -> tuple[str, object]:
    """The color, darker by as little as it takes (its channels scaled down together) for the colors picked so far
    to pass every pair, and the pair it fell furthest short of as it was (None if it passed). A color no shade
    of passes with is kept as it was, for pick_colors to say so."""
    first = None
    for step in range(100, -1, -1):
        shade = scaled(color, step / 100)
        problems = falls_short({**picked, name: shade}, pairs, base)
        if not problems:
            return shade, first
        first = first or min(problems, key=lambda p: p.ratio / p.pair.minimum)
    return color, None


def scaled(color: str, factor: float) -> str:
    return "#" + "".join(f"{round(c * factor * 255):02x}" for c in _rgb(color))


def darkened(color: str, target: float, measure=on_white) -> str:
    """The color, darker by as little as it takes to reach the target contrast (with white, or by
    measure)."""
    for step in range(100, -1, -1):
        if measure(scaled(color, step / 100)) >= target:
            break
    return scaled(color, step / 100)


def tint(color: str, amount: float = 0.1) -> str:
    """A light tint: the color a tenth of the way from white, as primary_soft is."""
    return "#" + "".join(f"{round(255 - (255 - c * 255) * amount):02x}" for c in _rgb(color))


def hue(color: str) -> float:
    return colorsys.rgb_to_hls(*_rgb(color))[0] * 360


def _colorful(color: str) -> bool:
    """Whether a color is a hue, not a gray: its channels' spread (chroma), measured against its lightness, so
    a dark color needs proportionally less (as saturation in HSV is)."""
    channels = _rgb(color)
    spread, value = max(channels) - min(channels), max(channels)
    return spread > COLORFUL or (value >= NEAR_BLACK and spread > COLORFUL * value / DARK)


def stylesheet_colors(css: str) -> Counter:
    """How often each six-digit color is used ('#fff' counts as '#ffffff')."""
    found = Counter()
    for c in re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", css):
        c = c.lower()
        found["#" + "".join(ch * 2 for ch in c[1:]) if len(c) == 4 else c] += 1
    return found


def candidates(counts: Counter) -> list[str]:
    """The city's colors, most used first: used at least MIN_USES times, colorful, and not CivicPlus's own."""
    return [c for c, n in counts.most_common() if n >= MIN_USES and _colorful(c) and c not in CIVICPLUS_COLORS]


def pick_colors(counts: Counter, pairs: list | None = None) -> tuple[dict, list[str]] | None:
    """[site.colors] from a site's stylesheets, and how each was chosen. The city's colors are its
    most used colorful ones (not CivicPlus's own). The most used and the next most used of a close hue
    are primary (the lighter) and primary_dark (the darker); accent is the most used of another hue,
    neither too light nor near black. Each is darkened as far as it must be to pass every pair it takes part
    in, in site/color-pairs.toml (pairs: those, unless given), so the colors pass python -m pipeline.contrast. A
    pair no shade passes (darkening a background under light text, say) is noted, for a person to choose."""
    pairs = color_pairs.load_pairs() if pairs is None else pairs
    base = color_pairs.stylesheet_colors()
    colors = candidates(counts)
    if not colors:
        return None
    first = colors[0]
    family = [c for c in colors if min(abs(hue(c) - hue(first)), 360 - abs(hue(c) - hue(first))) <= 30][:2]
    how = []
    if len(family) == 2:
        dark, primary = sorted(family, key=on_white, reverse=True)
        how.append(f"its two most used {_name(first)}s ({counts[family[0]]} and {counts[family[1]]} uses)")
    else:
        primary, dark = first, darkened(first, 15.0)
        how.append(f"its most used color ({counts[first]} uses), and a darker shade of it")
    others = [c for c in colors if c not in family and min(abs(hue(c) - hue(first)), 360 - abs(hue(c) - hue(first))) > 30
              and on_white(c) <= 11]
    accent = None
    if others:
        accent = others[0]
        how.append(f"the most used of another hue ({counts[accent]} uses)")
    picked = {}
    for name, color in (("primary", primary), ("primary_dark", dark), ("accent", accent)):
        if not color:
            continue
        shade, problem = passing(name, color, picked, pairs, base)
        if problem:
            p = problem.pair
            how.append(f"{name} darkened from {color} ({p.text} on {p.on} was {int(problem.ratio * 100) / 100:.2f} to 1, "
                       f"{p.kind} needs {p.minimum:g}) to pass")
        picked[name] = shade
    picked = {"primary": picked["primary"], "primary_dark": picked["primary_dark"],
              "primary_soft": tint(picked["primary"]), **({"accent": picked["accent"]} if "accent" in picked else {})}
    how.append("primary_soft a light tint of primary")
    for problem in falls_short(picked, pairs, base, chosen=True):
        p = problem.pair
        how.append(f"{p.text} on {p.on} is still {int(problem.ratio * 100) / 100:.2f} to 1 ({p.kind} needs {p.minimum:g}) "
                   "and no darker shade passes: choose by hand")
    return picked, how


def _name(color: str) -> str:
    """A rough name for a hue, for the config's comment."""
    h = hue(color)
    for limit, name in ((15, "red"), (45, "orange"), (70, "yellow"), (160, "green"), (190, "teal"), (255, "blue"),
                        (290, "purple"), (335, "magenta"), (360, "red")):
        if h <= limit:
            return name
    return "color"


def find_colors(town: NewTown, client) -> None:
    """[site.colors] from the stylesheets the city's homepage links."""
    links = re.findall(r"<link\b[^>]*>", town.site.get("home", ""), re.I)
    hrefs = [re.search(r'href="([^"]+\.css[^"]*)"', link) for link in links
             if re.search(r'rel="stylesheet"', link, re.I) and not re.search(r'media="print"', link, re.I)]
    counts = Counter()
    host = urlsplit(town.site["base_url"]).netloc
    for href in [h.group(1) for h in hrefs if h][:8]:
        url = urljoin(town.site["base_url"] + "/", href)
        if urlsplit(url).netloc != host or re.search(r"/App_Themes/ie\d|jquery", url, re.I):
            continue
        response = try_get(client, url)
        if response is not None:
            counts.update(stylesheet_colors(response.text))
    top = candidates(counts)[:3]
    if top:
        town.found(1, "Color candidates", ", ".join(f"{c} ({counts[c]} uses)" for c in top),
                   f"{host}'s stylesheets, most used first")
    picked = pick_colors(counts)
    if picked:
        town.site["colors"], town.site["colors_how"] = picked
        town.found(1, "Colors", ", ".join(f"{k} {v} ({on_white(v):.1f} to 1)" for k, v in picked[0].items()),
                   f"{host}'s stylesheets")


# ---- Step 2: codes ----------------------------------------------------------------------

def bls_area(name: str, state: str, text: str) -> tuple[str, str] | None:
    """The town's BLS area code and name: '<Town> city, MA' (a Census place, CT...), or '<Town> city/town, CT' (a
    Connecticut city whose land is its town's, CT...), else '<Town> town, MA' (a town, CS...)."""
    rows = {}
    for line in text.splitlines()[1:]:
        cells = line.rstrip("\r").split("\t")
        if len(cells) > 2:
            rows[cells[2].lower()] = cells[1]
    for kind in ("city", "city/town", "town"):
        area = f"{name} {kind}, {state}"
        if area.lower() in rows:
            return rows[area.lower()], area
    return None


def find_codes(town: NewTown, client, network: Path) -> None:
    """Step 2: the BLS series and the Census place or town, then the state's own codes."""
    fips = STATES[town.state].fips
    try:
        area = bls_area(town.name, town.state, client.get(BLS_AREAS).text)
    except FetchError as e:
        area = None
        town.note(2, f"BLS's area list could not be read ({e}).")
    codes = town.codes
    if area:
        code, area_name = area
        codes["labor"] = {"local_series": f"LAU{code}03", "area": code, "area_name": area_name}
        town.found(2, "BLS area", f"{code} ({area_name}); series LAU{code}03", BLS_AREAS)
        if code.startswith("CT"):
            codes["housing"] = {"bps_state": fips, "bps_place": code[4:9], "census_geo": f"16000US{fips}{code[4:9]}"}
        else:
            # A town (county subdivision): its Census code also has its county's, from TIGERweb.
            url = f"{fetch_place.TIGERWEB}/1/query?" + urlencode({"where": f"STATE='{fips}' AND COUSUB='{code[4:9]}'",
                                                                   "outFields": "GEOID", "returnGeometry": "false", "f": "json"})
            response = try_get(client, url)
            features = response.json().get("features") if response is not None else None
            if features:
                codes["housing"] = {"bps_state": fips, "bps_mcd": code[4:9],
                                    "census_geo": f"06000US{features[0]['attributes']['GEOID']}"}
    housing = codes.get("housing")
    if housing:
        check_census(town, client, housing)
    state_codes(town, client, network, import_module(LOOKUPS[town.state]))


def check_census(town: NewTown, client, housing: dict) -> None:
    """Whether Census Reporter has figures for the place (the housing page's), and whether it's a
    city or a town by law (TIGERweb, as pipeline.fetch_place reads it)."""
    geo = housing["census_geo"]
    response = try_get(client, f"{CENSUS_REPORTER}/{geo}")
    properties = response.json().get("properties", {}) if response is not None else {}
    if properties.get("population"):
        town.found(2, "Census place", f"{geo} ({properties.get('display_name')}, population {properties['population']:,})",
                   f"{CENSUS_REPORTER}/{geo}")
    else:
        housing["census_geo_unknown"] = True
        town.found(2, "Census place", f"{geo}: Census Reporter has no figures for it", f"{CENSUS_REPORTER}/{geo}")
    try:
        place = fetch_place.parse(client.get(fetch_place.query_url(geo)).json())
        town.codes["kind"] = place["kind"]
        town.found(2, "City or town", f"{place['name']}: a {place['kind']}", fetch_place.query_url(geo))
    except (FetchError, ValueError):
        town.note(2, "Whether the place is a city or a town could not be read from TIGERweb; the config says city.")


def state_codes(town: NewTown, client, network: Path, lookups) -> None:
    """The state's own codes for [finance] and [schools], as its lookups module finds them."""
    try:
        found = lookups.codes(town.name, client, network)
    except (FetchError, ValueError, KeyError) as e:
        town.note(2, f"The {town.state_name} codes could not be looked up ({e}).")
        return
    for what, answer, source in found.get("found", []):
        town.found(2, what, answer, source)
    for text in found.get("notes", []):
        town.note(2, text)
    town.codes["state"] = found


# ---- Step 3: wards ----------------------------------------------------------------------

def find_wards(town: NewTown, client) -> None:
    lookups = import_module(LOOKUPS[town.state])
    try:
        made = lookups.wards(town.name, client) if hasattr(lookups, "wards") else None
    except (FetchError, ValueError, KeyError) as e:
        town.note(3, f"The {town.state_name} ward file could not be made ({e}).")
        made = None
    if made:
        count = len(json.loads(made["text"])["features"])
        town.wards = {**made, "file": f"{town.slug}-{made['name']}.geojson"}
        town.found(3, "Wards and precincts", f"{count} precincts" + ("" if made["wards"] else ", no wards"),
                   made["source"])


# ---- Step 5: the config -----------------------------------------------------------------

def network_configs(network: Path) -> list[tuple[str, dict]]:
    """Each live town's config, merged over the network's layers."""
    return [(path.parent.parent.name, read_config(path, network)) for path in sorted(network.glob("towns/*/config/*.toml"))]


def inherited(network: Path, state: str) -> dict:
    """What the network's layers give a town in the state: its state's, then the network's."""
    found: dict = {}
    for path in layer_files(network, state):
        fill(found, read_toml(path), str(path), {})
    return found


def readers(config: dict) -> set[str]:
    """A config's meeting readers: agenda_center, civicplus, civicclerk..."""
    meetings = config.get("meetings", {})
    return ({k for k in ("agenda_center", "civicplus", "civicclerk", "legistar", "primegov", "dnn", "file_list") if k in meetings}
            | ({"civicplus"} if "calendar_feed" in meetings else set())
            | {s for s in ("proudcity", "wordpress", "laserfiche", "revize", "revize_calendar", "civiclive", "opengov",
                         "govoffice") if meeting_sources.table_of(s) in config})


def closest_town(town: NewTown, network: Path) -> None:
    """The live town to start from: the same meeting platform and state, else the same platform,
    else the same state; among those, the one whose list was checked last (the newest)."""
    mine = town_readers(town)
    best = None
    for folder, config in network_configs(network):
        if folder == town.folder:
            continue
        same_state = config.get("town", {}).get("state_abbr") == town.state
        theirs = readers(config)
        score = (2 * bool(mine & theirs) + same_state + (mine == theirs),
                 str(config.get("officials", {}).get("checked", "")))
        if best is None or score > best[0]:
            best = (score, folder, config)
    if best:
        town.template = {"folder": best[1], "config": best[2], "same_state": best[2]["town"]["state_abbr"] == town.state}
        town.found(5, "Started from", f"{best[2]['town']['name']}'s config", f"towns/{best[1]}/config/")


def own_section(section: dict, model: str, name: str) -> dict:
    """A section copied from the town started from, its text naming this town where it named that one:
    "Bangor's graduation rate" becomes "Augusta's graduation rate". The name inside another place's is left:
    "South Portland", "Dover-Foxcroft", "Worcester County"."""
    pattern = re.compile(rf"(?<![-\w])(?<![A-Z][a-z] )(?<![A-Z][a-z][a-z] )(?<![A-Z][a-z]{{3}} )(?<![A-Z][a-z]{{4}} )"
                         rf"{re.escape(model)}(?![-\w])(?! County)")
    return {k: pattern.sub(lambda m: name, v) if isinstance(v, str) and k != "slug" else v for k, v in section.items()}


def town_readers(town: NewTown) -> set[str]:
    site = town.site
    return ({"agenda_center"} if "agenda_center" in site else set()) | (
        {"civicplus"} if any(c["chosen"] for c in site.get("calendars", [])) else set()) | (
        {"civicclerk"} if "civicclerk" in site else set()) | ({"legistar"} if "legistar" in site else set()) | ({"primegov"} if "primegov" in site else set()) | (
        {"proudcity"} if "proudcity" in site else set()) | ({"wordpress"} if "wordpress" in site else set()) | (
        {"laserfiche"} if "laserfiche" in site else set()) | {s for s in ("revize", "revize_calendar", "civiclive", "opengov", "govoffice")
                                                              if s in site}


# Meeting systems with an address of their own (not the city website's), which a town on them alone links to.
PORTALS = {"civicclerk", "legistar", "primegov"}
# A city website's own tables, read without [meetings]: a town with only them has no [meetings] reader to pace, and no
# meetings/status.json.
WEBSITE_TABLES = {"revize", "revize_calendar", "civiclive", "govoffice"}
# Tables read without [meetings]: the city website's own, and a state's portal ([opengov_meetings]).
OWN_TABLES = WEBSITE_TABLES | {"opengov"}


def left_to_fill_in(text: str) -> list[str]:
    """A config's "To fill in" comments, each with its line number."""
    return [f"line {n}: {line.strip()}" for n, line in enumerate(text.splitlines(), 1) if FILL_IN in line]


def toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


class Config:
    """A config's text, written line by line, and what it leaves to fill in."""

    def __init__(self, inherited: dict | None = None):
        self.lines: list[str] = []
        self.todo: list[tuple[int, str]] = []
        # What the layers give the town, which the config leaves out; and the table being written.
        self.inherited = inherited or {}
        self.current: tuple[str, ...] = ()

    def comment(self, text: str) -> None:
        self.lines += textwrap.wrap(text, 78, initial_indent="# ", subsequent_indent="# ", break_on_hyphens=False,
                                    break_long_words=False)

    def fill_in(self, step: int, text: str) -> None:
        """A comment for a person: "# To fill in: ...", its next lines indented under it."""
        self.lines += textwrap.wrap(f"{FILL_IN} {text}", 78, initial_indent="# ", subsequent_indent="#   ",
                                    break_on_hyphens=False, break_long_words=False)
        self.todo.append((step, text))

    def table(self, name: str, comment: str = "", /, **values) -> None:
        if self.lines:
            self.lines.append("")
        if comment:
            self.comment(comment)
        self.header(f"[{name}]")
        self.set(**values)

    def header(self, line: str) -> None:
        """A table's header, [name] or [[name]]; the keys set after it are that table's."""
        self.lines.append(line)
        self.current = tuple(line.strip("[]").split("."))

    def given(self, key: str, value) -> bool:
        """Whether the layers already give the table being written this value."""
        table = self.inherited
        for name in self.current:
            table = table.get(name, {}) if isinstance(table, dict) else {}
        return isinstance(table, dict) and key in table and table[key] == value

    def set(self, comment: str = "", /, **values) -> None:
        """The values, but those left out (None) or that the layers give; the comment above them, if any is set."""
        lines = [f"{k} = {toml(v)}" for k, v in values.items() if v is not None and not self.given(k, v)]
        if lines and comment:
            self.comment(comment)
        self.lines += lines

    def blank(self) -> None:
        self.lines.append("")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def shared(town: NewTown, table: str, *keys: str, same_state: bool = False) -> dict:
    """Settings every town shares: the network's layers' (which the config then leaves out), else those of the
    town the config starts from."""
    values = dict(town.inherited.get(table, {}))
    if town.template and not (same_state and not town.template["same_state"]):
        values = {**town.template["config"].get(table, {}), **values}
    return {k: values[k] for k in keys if k in values}


def first_of_month_back(today: date, months: int) -> date:
    month = today.month - months
    return date(today.year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


def config_text(town: NewTown, short: bool = False) -> Config:
    """The town's config. With short, only a few weeks of meetings are fetched (step 6's copy)."""
    c = Config(town.inherited)
    site, template = town.site, town.template
    place, where = town.kind, f"{town.name}, {town.state_name}"
    domain = f"{town.folder}.publick.org"
    since = date(town.today.year, 1, 1)
    fetch_since = (town.today - timedelta(days=28)) if short else since
    summaries_since = first_of_month_back(town.today, 3)
    meetings = town_readers(town)
    governing = governing_body(town) or default_governing_body(town)

    c.comment(f"Site configuration for {where}. Everything town-specific lives here; the code is the Publick "
              "engine (github.com/publick-org/publick-engine).")
    c.lines.append("#")
    c.comment(f"Started on {town.today.isoformat()} by the engine's helper (python -m pipeline.new_town)"
              + (f", from {template['config']['town']['name']}'s config." if template else "."))
    c.fill_in(5, f"what the {place} uses for meetings, minutes, 311, and its school board, in a few sentences, as "
              "other towns' configs begin.")
    c.lines.append("#")
    c.comment("The site is in English and Spanish ([site] languages), as every town's is. The first runs draft the "
              "Spanish for the town's own text; a [strings.es] table can correct it.")
    c.blank()
    c.header("[site]")
    c.set(name=f"{town.name} Publick")
    c.set("The masthead shows name_prefix in dark ink and name_suffix in the accent color: the town, then the network.",
          name_prefix=f"{town.name} ", name_suffix="Publick")
    c.set(domain=domain)
    s = shared(town, "site", "network", "network_url", "repo_url", "timezone", "languages")
    c.set("The network of town sites this one belongs to, named in every page footer.",
          network=s.get("network", "Publick"), network_url=s.get("network_url", "https://publick.org"))
    c.set(tagline=f"Public data on how {where} decides and spends. Updated daily.")
    c.set("One line under the name at the top of every page.", masthead=f"An independent guide to {place} government in {where}")
    c.set(repo_url=s.get("repo_url"))
    c.set("Public contact address. Shown on the About and Accessibility pages when set.",
          contact_email=f"{town.folder}@publick.org")
    c.set(timezone=s.get("timezone", "America/New_York"), user_agent=f"{domain} (+https://{domain}/about/)")
    c.set("English at the site's root, Spanish under /es/.", languages=s.get("languages", ["en", "es"]))

    if site.get("colors"):
        colors = site["colors"]
        ratios = ", ".join(f"{on_white(v):.1f}" for v in colors.values() if v != colors["primary_soft"])
        c.blank()
        c.comment(f"From the {place} website's stylesheets ({urlsplit(site['base_url']).netloc}): "
                  + "; ".join(site["colors_how"]) + (". " if any("choose by hand" in h for h in site["colors_how"])
                  else ". Each passes every pair in the engine's site/color-pairs.toml ")
                  + f"(python -m pipeline.contrast; on white, {ratios} to 1).")
        c.fill_in(5, f"check the colors against the {place}'s website.")
        c.header("[site.colors]")
        c.set(**colors)
    else:
        c.blank()
        c.fill_in(5, f"[site.colors], the most used colors in the {place} website's stylesheet, each passing every pair in the engine's site/color-pairs.toml (python -m pipeline.contrast).")

    c.table("town", name=town.name, state=town.state_name, state_abbr=town.state, official_site=town.url.rstrip("/"))
    if town.wards and not town.wards["wards"]:
        c.comment(f"{town.name} has no wards: its areas are its voting precincts ({town.wards['no_wards']}).")
        c.set(areas="precincts")

    c.blank()
    c.comment("Sections appear in the main navigation in this order. Each one is a folder under site/pages/<slug>/ "
              "and is served at https://<domain>/<slug>/.")
    sections = {s["slug"]: s for s in (template["config"].get("sections", []) if template else [])}
    what = (f"on the {place} calendar and in its Agenda Center" if {"civicplus", "agenda_center"} <= meetings
            else f"in the {place}'s Agenda Center" if "agenda_center" in meetings
            else f"on the {place} calendar" if "civicplus" in meetings else "")
    summary = (f"Every board and committee meeting {what}, with agendas, and minutes from {since:%B %Y} on." if what
               else f"When the {governing}, its committees, and the {place}'s boards and commissions meet, with agendas, "
                    f"and minutes from {since:%B %Y} on.")
    order = [("meetings", {"title": "Meetings", "summary": summary})]
    if town.state in LOOKUPS:
        model = template["config"]["town"]["name"] if template else ""
        copied = {slug: own_section(sections[slug], model, town.name) for slug in ("schools", "budget", "housing")
                  if slug in sections}
        order += list(copied.items())
        if copied:
            named = any(copied[slug] != sections[slug] for slug in copied)
            c.fill_in(5, f"check that the summaries copied from {model}'s config ({', '.join(copied)})"
                         + (f", {model} changed to {town.name}," if named else "") + f" fit {town.name}.")
    for slug, section in order:
        c.header("[[sections]]")
        c.lines.append(f"slug = {toml(slug)}")
        c.set(**{k: section[k] for k in ("title", "nav", "summary") if k in section}, status="live")
        c.blank()
    c.fill_in(4, "the Officials page's section (below, commented out), once [officials] is filled in.")
    c.lines += ["# [[sections]]", '# slug = "officials"', '# title = "Who represents you"', '# nav = "Officials"',
                f'# summary = "The mayor, {governing}, and School Committee, by office and by ward, and how to reach them."',
                '# status = "live"', ""]
    about = sections.get("about", {"title": "About", "summary": "Data sources, update schedule, metric definitions, and corrections."})
    c.header("[[sections]]")
    c.lines.append('slug = "about"')
    c.set(title=about["title"], summary=about["summary"], status="live")

    a = shared(town, "analytics", "goatcounter", "public_stats")
    c.table("analytics", "Page view counting with GoatCounter, on the network's site; prefix is this town's folder.",
            goatcounter=a.get("goatcounter", "publick"), prefix=town.folder, public_stats=a.get("public_stats", ""))

    config_meetings(c, town, governing, fetch_since, short)

    st = shared(town, "storage", "endpoint", "region", "bucket", "public_url")
    c.table("storage", "Agenda and minutes PDFs live in the network's documents bucket, not in git (see "
            "pipeline/documents.py for its keys or credentials).", **st, prefix=town.folder)
    if not st and not c.inherited.get("storage"):
        c.fill_in(5, "the bucket's endpoint (or region, on Amazon S3), bucket and public_url, as every town's.")
    sm = shared(town, "summaries", "model", "effort", "max_per_run", "input_price", "output_price", "long_prompt_tokens",
                "long_input_price", "long_output_price", "max_cost_per_run")
    c.table("summaries", "Plain-English agenda text and previews, and decisions from minutes, written by a language "
            "model and labeled as AI-generated on the site. Only meetings from `since` on are summarized, about three "
            "months before launch: a new town's site starts with its recent meetings, not its whole history.",
            model=sm.get("model"), effort=sm.get("effort"), since=summaries_since.isoformat(),
            max_per_run=sm.get("max_per_run"))
    c.set("Prices per million tokens, for the spending limit below; a model priced higher for a long prompt has its "
          "long_ prices too.",
          input_price=sm.get("input_price"), output_price=sm.get("output_price"),
          long_prompt_tokens=sm.get("long_prompt_tokens"), long_input_price=sm.get("long_input_price"),
          long_output_price=sm.get("long_output_price"))
    c.set("A ceiling for one run. The network's monthly summary budget (SUMMARY_BUDGET in "
          ".github/workflows/network.yml) decides what each run may spend, new documents first.",
          max_cost_per_run=sm.get("max_cost_per_run"))

    c.blank()
    c.fill_in(5, f'how residents can take part, per board ([participation."{governing}"], [participation."School '
              'Committee"]): comment, source_title, source_url, video_title, video_url, each from the board\'s own '
              "rules or agendas; and optionally written, the board's standing instructions for written comment "
              "(address, deadline, subject line), kept out of comment.")
    terms = c.inherited.get("terms", {})
    # Terms the layers give by language are in every town's glossary already (pipeline/glossary.py).
    given = [t for t, v in terms.items() if isinstance(v, dict)]
    defined = [t for t, v in terms.items() if not isinstance(v, dict)]
    c.fill_in(5, "[[glossary]], terms that come up in this city's agendas and mean something of its own here, each from "
              "an official page."
              + (f" The state's and the network's terms are in its glossary already: {', '.join(given)}." if given else "")
              + (f" A term the layers define needs only its term, for their definition: {', '.join(defined)}." if defined else ""))

    config_codes(c, town)
    platform = next((n for k, n in (("agenda_center", "Agenda Center"), ("civicclerk", "CivicClerk"), ("legistar", "Legistar"),
                                              ("primegov", "PrimeGov"))
                     if k in meetings), "city calendar")
    sources = [{"label": f"Meetings ({platform})",
                "file": "meetings/status.json", "max_days": 2}]
    if "proudcity" in site:
        sources.append({"label": "Meetings (ProudCity)", "file": "meetings/" + meeting_sources.status_file("proudcity"), "max_days": 2})
    if "wordpress" in site:
        sources.append({"label": "Meetings (city website)", "file": "meetings/" + meeting_sources.status_file("wordpress"), "max_days": 2})
    if "laserfiche" in site:
        sources.append({"label": "Agendas and minutes (Laserfiche)", "file": "meetings/" + meeting_sources.status_file("laserfiche"),
                        "max_days": 2})
    if "civiclive" in site:
        sources.append({"label": "Meetings (city website)", "file": "meetings/" + meeting_sources.status_file("civiclive"),
                        "max_days": 2})
    if "revize_calendar" in site:
        sources.append({"label": "Meetings (city calendar)", "file": "meetings/" + meeting_sources.status_file("revize_calendar"),
                        "max_days": 2})
    if "revize" in site:
        sources.append({"label": "Agendas and minutes (city website)", "file": "meetings/" + meeting_sources.status_file("revize"),
                        "max_days": 2})
    if "govoffice" in site:
        sources.append({"label": "Agendas and minutes (town website)",
                        "file": "meetings/" + meeting_sources.status_file("govoffice"), "max_days": 2})
    if "opengov" in site:
        sources.append({"label": "Meetings (Open Meetings portal)",
                        "file": "meetings/" + meeting_sources.status_file("opengov"), "max_days": 2})
    if not town_readers(town) - OWN_TABLES:
        # A Revize or CivicLive site, or the state's portal, alone: no [meetings] reader writes meetings/status.json.
        sources = sources[1:]
    fr = shared(town, "freshness", "summary_grace_days")
    c.table("freshness", "How often each data source should update. Figures published monthly or yearly are judged by "
            "the engine, by the period they cover (pipeline/rhythms.py).",
            summary_grace_days=fr.get("summary_grace_days", 2))
    c.lines.append("sources = [")
    c.lines += [f"  {{ label = {toml(s['label'])}, file = {toml(s['file'])}, max_days = {s['max_days']} }}," for s in sources]
    c.lines.append("]")

    config_311(c, town)
    config_officials(c, town, governing)
    c.table("digest", "The weekly digest by email, from launch: the signup on /digest/, and the network's scheduler "
            "emails each town with this table. A week with no meetings and no new minutes has no issue, so a town with "
            "no data yet sends nothing.", **shared(town, "digest", "signup", "provider", "privacy_url"))
    return c


def config_meetings(c: Config, town: NewTown, governing: str, since: date, short: bool) -> None:
    site, place = town.site, town.kind
    base = site["base_url"]
    if "agenda_center" in site:
        archive_url, archive_name = f"{base}/AgendaCenter", f"{place}'s Agenda Center"
    elif "civicclerk" in site:
        archive_url, archive_name = site["civicclerk"]["portal_url"], f"{place}'s CivicClerk portal"
    elif "legistar" in site:
        archive_url, archive_name = legistar.site_url(site["legistar"]["client"]), f"{place}'s Legistar calendar"
    elif "primegov" in site:
        archive_url, archive_name = primegov.portal_url(site["primegov"]["client"]), f"{place}'s PrimeGov portal"
    elif "proudcity" in site:
        archive_url, archive_name = proudcity.page_url(site["proudcity"]), f"{place}'s website"
    elif "wordpress" in site:
        archive_url, archive_name = tribe.page_url(site["wordpress"]), f"{place}'s calendar"
    elif "civiclive" in site:
        archive_url, archive_name = site["civiclive"]["index_url"], f"{place}'s website"
    elif "govoffice" in site:
        archive_url, archive_name = site["govoffice"]["site_url"], f"{place}'s website"
    elif "revize" in site:
        found = site["revize"]
        archive_url = found["index"][0] if found["index"] else next(iter(found["boards"].values()))
        archive_name = f"{place}'s website"
    elif "revize_calendar" in site:
        archive_url, archive_name = f"{base}/calendar.php", f"{place}'s website"
    elif "opengov" in site and "CivicPlus" not in site.get("platforms", []):
        archive_url, archive_name = opengov.DASHBOARD, "Rhode Island's Open Meetings portal"
    else:
        archive_url, archive_name = f"{base}/Archive.aspx", f"{place}'s Archive Center"
    readers_found = [n for k, n in (("civicplus", f"the {place} calendar"), ("agenda_center", "its Agenda Center"),
                                    ("civicclerk", "its CivicClerk portal"), ("legistar", "its Legistar system"),
                                    ("primegov", "its PrimeGov portal"), ("proudcity", "its website (ProudCity)"),
                                    ("wordpress", "its website's calendar"),
                                    ("revize_calendar", "its website's calendar (Revize)"),
                                    ("revize", "its boards' Agendas & Minutes pages (Revize)"),
                                    ("civiclive", "its website's boards' pages ([civiclive_meetings] below)"),
                                    ("govoffice", "its website's agendas and minutes pages ([govoffice_meetings] below)"),
                                    ("opengov", "Rhode Island's Open Meetings portal ([opengov_meetings] below)"))
                     if k in town_readers(town)]
    # A city website's meeting posts (ProudCity's, a Revize or CivicLive site's) are read by a table of their own, not
    # [meetings]: a town with only them, or them and a portal, has no CivicPlus site for [meetings] base_url to name.
    portal_only = town_readers(town) - {"proudcity", "wordpress"} - OWN_TABLES <= PORTALS
    c.table("meetings", f"Public meetings, from {' and '.join(readers_found)}.",
            base_url=base if not portal_only else None,
            calendar_url=archive_url if portal_only else None,
            archive_url=archive_url, archive_name=archive_name,
            governing_body=governing if governing != "City Council" else None)
    website_only = not town_readers(town) - OWN_TABLES
    if website_only:
        # A Revize or CivicLive site alone: its tables have their own pace, and [meetings] reads nothing to pace.
        pass
    elif site.get("resets"):
        c.comment(f"The {place}'s site resets some connections ({site['resets']} of the helper's); a slower pace and "
                  "the client's retries help.")
        c.set(request_delay=5.0)
    elif "CivicPlus" in site.get("platforms", []):
        c.comment("CivicPlus sites reset some connections (Beverly's, Lawrence's, Lowell's, Methuen's, Waltham's); a "
                  "slower pace and the client's retries help.")
        c.set(request_delay=5.0)
    else:
        c.set(request_delay=3.0)
    if not website_only:
        c.set(max_event_pages=10 if short else 40)
    if portal_only and town_readers(town) & PORTALS:
        boards = sorted(b for b in categories(town) if b.lower() not in CATCH_ALL)
        c.fill_in(5, "check each of the portal's categories below is a public body, named as the city names it, and "
                  "leave out any that isn't" + (" (those named for the meetings under its catch-all category, "
                                                "each named at least twice, included)." if any(
                      (e.get("categoryName") or "").strip().lower() in CATCH_ALL
                      for e in site.get("civicclerk", {}).get("events", [])) else "."))
        c.lines.append("boards = [")
        c.lines += [f"  {toml(b)}," for b in boards]
        c.lines.append("]")

    calendars = site.get("calendars", [])
    chosen = [cal for cal in calendars if cal["chosen"]]
    if chosen:
        others = [cal["name"] for cal in calendars if not cal["chosen"]]
        mixed = [cal["name"] for cal in chosen if cal["mixed"]]
        c.table("meetings.civicplus", f"The {place} calendar, read month by month: the meetings the {place} lists "
                f"before their agendas are posted, with their times and places. Read: the calendars whose events, "
                f"over the last three months and the next three, were mostly meetings"
                + (f", and {', '.join(mixed)}, with meetings of the {place}'s boards among its other events" if mixed else "")
                + "." + (f" Not read: {', '.join(others)}." if others else ""), calendars=[cal["name"] for cal in chosen])
        if any(cal["meetings"] < cal["events"] for cal in chosen):
            c.comment("Some of their events aren't meetings: only titles with a word for a public body (the engine's "
                      "list, fetch_meetings.BOARD_WORD) are kept.")
            c.set(boards_only=True)
            # A mixed calendar's other meetings (a neighborhood meeting on a street project) are left out on purpose.
            boards = {"boards_only": True}
            dropped = sorted({t for cal in chosen if not cal["mixed"] for t in cal["titles"] if not matches(boards, t)})
            # Every calendar with events besides its meetings: those kept only for a word a community event has
            # too ("Green Team Cleanup", "School District Vacation", "Housing Trust Fund Deadline") first.
            kept = sorted({t for cal in chosen if cal["meetings"] < cal["events"] for t in cal["titles"] if matches(boards, t)},
                          key=lambda t: (not loose_only(t), t))
            if dropped:
                c.fill_in(5, "boards_only leaves out these meetings; an include_pattern of the board's name in them "
                          "brings them back: " + "; ".join(f'"{t}"' for t in dropped[:6]) + ".")
            if kept:
                c.fill_in(5, "boards_only keeps these from calendars with other events; an exclude_pattern can leave out "
                          "any that aren't a board's meetings: " + "; ".join(f'"{t}"' for t in kept[:KEPT_LISTED])
                          + (f"; and {len(kept) - KEPT_LISTED} more (the report's calendars)" if len(kept) > KEPT_LISTED else "")
                          + ".")
        if "agenda_center" in site:
            c.comment("A meeting on the calendar and in the Agenda Center is shown once.")
        c.fill_in(5, "check the calendars read, and any left out that list meetings.")

    c.table("meetings.aliases")
    if town_readers(town) in ({"civiclive"}, {"govoffice"}):
        c.comment("Names a file gives for a board other than its page's (python -m pipeline.listings).")
    else:
        c.fill_in(5, "board names the engine doesn't fix itself: a calendar meeting next to an Agenda Center one of "
                  "the same day, not shown as one, needs an alias (python -m pipeline.listings, in the report).")

    if "agenda_center" in site:
        c.table("meetings.agenda_center", base_url=base)
        c.comment("The first run lists meetings from here, and minutes are collected from here on.")
        c.set(since=since.isoformat())
        boards = [civicplus.parse_title(t)["body"] for cal in site.get("calendars", []) if cal["chosen"] for t in cal["titles"]]
        others = posted_under(site["agenda_center"], boards, town.name)
        if others:
            c.blank()
            c.fill_in(5, "[meetings.agenda_center.committees.\"<category>\"]: committees and other bodies posted under "
                      "another's category, each by a phrase in its titles: "
                      + "; ".join(f'under "{cat}", ' + ", ".join(f'"{t}"' for t in titles) for cat, titles in others.items())
                      + ".")
    if "civicclerk" in site:
        cc = site["civicclerk"]
        c.table("meetings.civicclerk", api_url=cc["api_url"], portal_url=cc["portal_url"])
        c.comment("Meetings, agendas, and minutes are collected from here on.")
        c.set(since=since.isoformat())
        if any((e.get("categoryName") or "").strip().lower() in CATCH_ALL for e in cc.get("events", [])):
            c.set("Most of the portal's meetings are under a catch-all category, and some are named for an item, "
                  "not a board: those go under the board their category names.", board_from_category=True)
    if "legistar" in site:
        c.table("meetings.legistar", client=site["legistar"]["client"])
        c.comment("Meetings, agendas, and minutes are collected from here on.")
        c.set(since=since.isoformat())
    if "primegov" in site:
        c.table("meetings.primegov", client=site["primegov"]["client"])
        c.comment("Meetings, agendas, and minutes are collected from here on.")
        c.set(since=since.isoformat())
        c.fill_in(5, "include_pattern, the boards to collect: a portal of every board can list hundreds of meetings "
                  "a year, each summarized.")
    if "proudcity" in site:
        config_proudcity(c, town, since)
    if "wordpress" in site:
        config_wordpress(c, town, since)
    if "laserfiche" in site:
        config_laserfiche(c, town, since)
    if "civiclive" in site:
        config_civiclive(c, town, since)
    if "govoffice" in site:
        config_govoffice(c, town, since)
    if "revize" in site:
        config_revize(c, town, since)
    if "revize_calendar" in site:
        config_revize_calendar(c, town, since)
    if "opengov" in site:
        config_opengov(c, town, since)
    if "archive" in site and not any(k in site for k in ("agenda_center", "civicclerk", "legistar", "primegov", "proudcity",
                                                         "wordpress", "laserfiche", "revize", "revize_calendar")):
        agendas = any(civicplus.collection_body(col["name"])[1] == "agendas" for col in site["archive"])
        c.table("archive", "Minutes from the city's Archive Center. Minutes for meetings on or after minutes_since are "
                "collected" + (", and the agenda collections' agendas on or after agendas_since." if agendas else "."),
                index="Archive.aspx", minutes_since=since.isoformat(), **({"agendas_since": since.isoformat()} if agendas else {}))
        c.fill_in(5, "[archive.aliases], the Archive Center's collection names for boards the calendar names otherwise.")

    board = school_board(town)
    if board:
        c.blank()
        c.comment(f"The {board} posts with the other boards (\"{board}\").")
    else:
        c.blank()
        c.fill_in(1, "the School Committee's meetings: where the district posts them ("
                  + ", ".join(f"[{t}]" for t in meeting_sources.TABLES) + "), named in the Meetings section's "
                  "summary and in [freshness] sources; a platform the engine doesn't read is left out and said so "
                  "(ADDING-A-TOWN.md, step 1)." + school_site_gap(town))


def school_site_gap(town: NewTown) -> str:
    """What the district's website answered, when it refused the helper: with no school board in the town's own
    listings, its meetings are left out until the district allows Publick's crawler or the clerk posts them."""
    found = town.site.get("school_site") or {}
    if not found.get("refused"):
        return ""
    platform = "Finalsite site" if found["finalsite"] else "site"
    what = "answers with a browser check" if found["refused"] == "check" else "refuses automated readers"
    return (f" The district's {platform} ({found['url']}) {what}, so nothing on it reads, and the {town.kind}'s "
            "listings don't post the school board: find the clerk's posting of it, if any, or leave it out and say so "
            "in the Meetings section's summary.")


def config_proudcity(c: Config, town: NewTown, since: date) -> None:
    """[proudcity_meetings]: the site, and its boards from the names its meeting titles begin with."""
    found = town.site["proudcity"]
    others = sorted(town_readers(town) - {"proudcity"})
    c.table("proudcity_meetings", f"Every board's meetings, agendas and minutes from the {town.kind}'s ProudCity website: "
            f"{len(found['titles'])} meeting posts in the last year.",
            site_url=found["site_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat())
    if others:
        c.fill_in(1, f"the website and {', '.join(others)} both list meetings: read each board from one of them, and leave "
                  "the other's boards out.")
    c.fill_in(5, "exclude_pattern, for posts that aren't a board's meeting (an executive session, a site visit, a "
              "notice).")
    c.header("[proudcity_meetings.bodies]")
    c.fill_in(5, "each name the titles begin with (by how many posts have it) mapped to the board's name as the "
              f"{town.kind} names it; leave out any that isn't a public body.")
    for name, n in proudcity_bodies(found["titles"], town.name):
        c.lines.append(f"{toml(name)} = {toml(name)}   # {n}")


def config_opengov(c: Config, town: NewTown, since: date) -> None:
    """[opengov_meetings]: every public body named for the town on the state's Open Meetings portal, each shown as its
    name less the town's (opengov.board_name()), so no body is left to map."""
    found = town.site["opengov"]
    c.table("opengov_meetings", "Every public body's meetings, agendas and minutes from the Secretary of State's Open "
            f"Meetings portal, where each files them: every body whose name begins with {found['prefix']!r}, shown "
            f"without it ({found['meetings']} meetings in the last {OPENGOV_DAYS} days and ahead).",
            page_url=opengov.DASHBOARD, source_name="Rhode Island Open Meetings portal", since=since.isoformat(),
            prefix=found["prefix"], every_body=True)
    if found["bodies"]:
        c.comment("Upcoming, as shown: " + "; ".join(f"{k} as {v}" for k, v in found["bodies"].items()) + ".")


def config_civiclive(c: Config, town: NewTown, since: date) -> None:
    """[civiclive_meetings]: the page that lists the boards, and the pages on it with no document library left out."""
    found = town.site["civiclive"]
    others = sorted(town_readers(town) - {"civiclive"})
    c.table("civiclive_meetings", f"Every board's agendas and minutes, from the document libraries of the pages the "
            f"{town.kind}'s page of boards links: {len(found['boards'])} pages, {len(found['exclude'])} of them with no "
            "library, left out.",
            index_url=found["index_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat())
    c.set(exclude=found["exclude"])
    if others:
        c.fill_in(1, f"the boards' pages and {', '.join(others)} both list meetings: read each board from one of them, "
                  "and leave the other's boards out.")
    c.fill_in(5, "exclude any other page on the list that isn't one public body's own meetings (a department's page, "
              "a shared page of notices).")


def config_govoffice(c: Config, town: NewTown, since: date) -> None:
    """[govoffice_meetings]: the site alone; its reader finds the boards' pages of agendas and minutes from the site's
    menu each run, and names each board from it, so nothing is left to map."""
    found = town.site["govoffice"]
    c.table("govoffice_meetings", f"Every board's agendas and minutes, from the pages of the {town.kind}'s GovOffice "
            f"website that its menu names for them ({len(found['pages'])} found, of "
            f"{len({p['board'] for p in found['pages'] if p['board']})} boards), read each run, so a page added later is read too.",
            site_url=found["site_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat())
    c.comment("Found: " + "; ".join(f"{p['name']} ({p['board'] or 'its folders name the boards'})" for p in found["pages"][:12])
              + ("; ..." if len(found["pages"]) > 12 else "") + ".")
    kinds: dict[str, set] = {}
    for page in found["pages"]:
        if page["board"]:
            kinds.setdefault(page["board"], set()).add(page["kind"])
    one = sorted(b for b, k in kinds.items() if None not in k and len(k) == 1)
    if one:
        c.comment("Boards with pages of only agendas or only minutes in the menu (a board the site names two ways is "
                  "two; pages = {...} can name a page's board): " + ", ".join(one) + ".")


def config_laserfiche(c: Config, town: NewTown, since: date) -> None:
    """[laserfiche_meetings]: the repository, and its boards from the names its agendas and minutes give."""
    found = town.site["laserfiche"]
    c.table("laserfiche_meetings", f"Every board's agendas and minutes from the {town.kind}'s Laserfiche repository, "
            f"linked from {found['page_url']}.",
            portal_url=found["portal_url"], repository=found["repository"], page_url=found["page_url"],
            source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}", since=since.isoformat())
    if found["browser_check"]:
        c.comment("The portal answers a request for a file with a browser check, never worked around: its agendas and "
                  "minutes are linked, not saved, and get no summaries"
                  + (", but for the copies the page below posts on the town's own site." if found.get("copies") else "."))
        c.set(download=False)
    elif found["browser_check"] is None:
        c.fill_in(1, "whether the portal gives a file for download: the helper couldn't tell. If it answers with a "
                  "browser check, set download = false.")
    if found.get("copies"):
        c.set(copies_from=[found["page_url"]])
    c.fill_in(5, "exclude_pattern, for entries whose names say agenda or minutes but aren't a board's meeting's.")
    c.header("[laserfiche_meetings.bodies]")
    c.fill_in(5, "each name the entries give (by how many of the newest have it) mapped to the board's name as the "
              f"{town.kind} names it, one board under each of its names; leave out any that isn't a public body.")
    for name, n in laserfiche_bodies(found["names"], town.name):
        c.lines.append(f"{toml(name)} = {toml(name)}   # {n}")


def config_wordpress(c: Config, town: NewTown, since: date) -> None:
    """[wordpress_meetings]: the site, and its calendar's categories, those naming a kind of body taken as boards'
    meetings, the others commented out."""
    found = town.site["wordpress"]
    others = sorted(town_readers(town) - {"wordpress"})
    c.table("wordpress_meetings", f"Every board's meetings from the {town.kind}'s WordPress calendar (The Events Calendar).",
            site_url=found["site_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat())
    if others:
        c.fill_in(1, f"the calendar and {', '.join(others)} both list meetings: read each board from one of them, and leave "
                  "the other's boards out.")
    c.fill_in(5, "exclude_categories and exclude_pattern, for events in a board's category that aren't its meetings (a "
              "community event filed under a department's category too, a school council).")
    if found["library"]:
        c.fill_in(5, "[wordpress_meetings.documents], agenda_category and minutes_category, if the site's document library "
                  "(/wp-json/wp/v2/public-documents) posts the agendas and minutes, each linking its event, as Brockton's does "
                  "(pipeline/wpdocs.py).")
    c.header("[wordpress_meetings.categories]")
    c.fill_in(5, "each category of a board's meetings mapped to the board's name as the "
              f"{town.kind} names it (with its number of events); the others are commented out: take in any that is a "
              "board's, leave out any that isn't.")
    for name, n in found["categories"]:
        line = f"{toml(name)} = {toml(name)}   # {n} events"
        c.lines.append(line if BOARD_WORD.search(name) else f"# {line}")


def revize_pace(c: Config, town: NewTown) -> None:
    """A slower pace for a Revize table, where the site reset some of the helper's connections."""
    if town.site.get("resets"):
        c.comment(f"The {town.kind}'s site resets some connections ({town.site['resets']} of the helper's); a slower "
                  "pace and the client's retries help.")
        c.set(request_delay=5.0)


def config_revize(c: Config, town: NewTown, since: date) -> None:
    """[revize_meetings]: the site, the lists of its boards' pages (index), and each board's page found there."""
    found = town.site["revize"]
    c.table("revize_meetings", f"Every board's meetings, agendas and minutes from the {town.kind} website's \"Agendas & "
            f"Minutes\" pages (Revize): {len(found['boards'])} boards' pages"
            + (", found on the site's lists of them (index). Each run reads the lists too, and a board's page the "
               f"{town.kind} adds there is read from then on, named as the list names it, and warned of once."
               if found["index"] else ", linked from its homepage."),
            site_url=found["site_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat())
    revize_pace(c, town)
    root = revize.site_root(found["site_url"])
    if found["index"]:
        c.set(index=[u[len(root):] if u.startswith(root) else u for u in found["index"]])
    others = sorted(town_readers(town) - {"revize"})
    if others:
        c.fill_in(1, f"the boards' pages and {', '.join(others)} both list meetings: read each board from one of them, "
                  "and leave the other's boards out (skip_pages here, exclude_pattern there).")
    c.header("[revize_meetings.boards]")
    c.fill_in(5, f"each board's name as the {town.kind} names it (from the list's label or the page's heading); a page "
              "that isn't a public body's goes in skip_pages above, and out of this table.")
    for name, url in found["boards"].items():
        c.lines.append(f"{toml(name)} = {toml(url[len(root):] if url.startswith(root) else url)}")


def config_revize_calendar(c: Config, town: NewTown, since: date) -> None:
    """[revize_calendar_meetings]: the site's webspace and server, its calendars whose events are mostly meetings, and
    the names their meetings go by, each its own board until a person maps it."""
    found = town.site["revize_calendar"]
    chosen = [cal for cal in found["calendars"] if cal["name"] in found["chosen"]]
    others = [cal for cal in found["calendars"] if cal["name"] not in found["chosen"]]
    c.table("revize_calendar_meetings", f"Every board's meetings from the {town.kind} website's calendar (Revize): its "
            "calendars whose events over the last year and the next two months were mostly meetings"
            + (". Not read: " + "; ".join(f"{cal['name']} ({cal['meetings']} meetings of {cal['events']} events)"
                                           for cal in others) if others else "") + ".",
            site_url=found["site_url"], source_name=f"City of {town.name}" if town.kind == "city" else f"Town of {town.name}",
            since=since.isoformat(), webspace=found["webspace"], server=found["server"],
            calendars=[cal["name"] for cal in chosen])
    revize_pace(c, town)
    c.fill_in(5, "check the calendars read, and any left out that list meetings; exclude_pattern, for events that aren't "
              f"one of the {town.kind}'s boards' meetings (a region's, a school district's read elsewhere, a notice).")
    names = Counter()
    for cal in chosen:
        names.update(cal["titles"])
    c.header("[revize_calendar_meetings.bodies]")
    c.fill_in(5, "each name the events' titles give (by how many events have it) mapped to the board's name as the "
              f"{town.kind} names it, one board under each of its names; leave out any that isn't a public body.")
    for name, n in [(name, n) for name, n in names.most_common() if n >= MIN_MEETINGS][:40]:
        c.lines.append(f"{toml(name)} = {toml(name)}   # {n}")


# A title naming a body of its own: a committee, a trust, a joint meeting with another board.
BODY_KINDS = r"committees?|subcommittees?|sub committees?|trust fund|trustees|task force|working group|boards?|commissions?|councils?"
OTHER_BODY = rf"\b({BODY_KINDS})\b"


def body_kinds(text: str) -> set[str]:
    """The kinds of body a text names: 'Sub Committees' and 'subcommittee' are one kind."""
    return {k.replace(" ", "").rstrip("s") for k in re.findall(OTHER_BODY, text)}


def posted_under(rows: list[dict], boards: list[str] = (), town: str = "", most: int = 8) -> dict[str, list[str]]:
    """Agenda Center titles naming a body other than their category's: one that names another kind of
    body (Beverly's council committees under the City Council), or a board the city's calendars list
    (Waltham's "Bio-Safety", whose agendas are under the Board of Health). Up to three titles for each
    of the `most` categories with the most of them."""
    town_words = words(town).strip()
    # A calendar's board of two words or more: "Public" (from a "Public Meeting") names none.
    others = {b for b in (words(re.sub(rf"^{re.escape(town)}\s+", "", b, flags=re.I)).strip() for b in boards)
              if len(b.split()) > 1}
    found: dict[str, dict[str, None]] = {}
    for r in rows:
        own = {words(r["category"]).strip(), words(agendacenter.natural_name(r["category"])).strip()}
        title = re.sub(r"\s*\(PDF\)?$|\s*\(PDF$", "", r["title"]).strip()
        rest = words(title)
        # The longer name first: removing a shorter one inside it first would leave the rest of it behind.
        for name in sorted(own, key=lambda n: (-len(n), n)):
            # The category's own name, with the kind of body it is ("Economic & Community Development Committee").
            rest = re.sub(rf" {re.escape(name)}(?: (?:{BODY_KINDS}))? ", " ", rest)
        rest = re.sub(r" committee of the whole ", " ", rest)
        if town_words:
            rest = rest.replace(f" {town_words} ", " ")
        named = [b for b in others if f" {b} " in rest and not any(b in name or name in b for name in own)]
        # A category that is itself a committee ("City Council Finance Sub Committee") names its own kind.
        if not body_kinds(rest) <= body_kinds(words(r["category"])) or named:
            found.setdefault(r["category"], {})[title] = None
    ranked = sorted(found.items(), key=lambda item: -len(item[1]))[:most]
    return {cat: sorted(titles, key=len)[:3] for cat, titles in ranked}


def config_codes(c: Config, town: NewTown) -> None:
    codes, state = town.codes, town.state
    package = f"pipeline/states/{state.lower()}/__init__.py"
    lookups = import_module(LOOKUPS[state])
    found = codes.get("state", {})
    for table, comment, what in (("schools", lookups.SCHOOLS, "the town's school district"),
                                 ("finance", lookups.FINANCE, "the state's codes for the town")):
        todo = found.get(f"{table}_todo")
        if found.get(table):
            c.table(table, comment, **found[table])
            if todo:
                c.fill_in(2, todo)
        else:
            c.blank()
            c.fill_in(2, todo or f"[{table}], {what} (the keys in the engine's {package}).")
        if found.get(f"{table}_comment"):
            c.comment(found[f"{table}_comment"])

    housing = codes.get("housing")
    h = shared(town, "housing", "bps_region", "bps_prefix", "state_geo", "shi_url", same_state=True)
    if housing:
        c.table("housing", "Housing: Census building permits (state and place FIPS codes), American Community Survey "
                "through Census Reporter (geo ids)"
                + (", and the state's Subsidized Housing Inventory PDF (the town's name as the PDF lists it)." if "shi_url" in h else "."),
                bps_region=h.get("bps_region", "Northeast Region"), bps_prefix=h.get("bps_prefix", "ne"),
                bps_state=housing["bps_state"], bps_place=housing.get("bps_place"), bps_mcd=housing.get("bps_mcd"))
        if housing.get("census_geo_unknown"):
            c.fill_in(2, f"census_geo: Census Reporter has no figures for {housing['census_geo']}, the place BLS "
                      f"lists; find the town's place on censusreporter.org (Methuen's is \"Methuen Town\").")
            c.lines.append(f"# census_geo = {toml(housing['census_geo'])}")
        else:
            c.set(census_geo=housing["census_geo"])
        c.set(state_geo=h.get("state_geo", f"04000US{STATES[state].fips}"), shi_url=h.get("shi_url"),
              shi_name=town.name if "shi_url" in h else None)
    else:
        c.blank()
        c.fill_in(2, "[housing], the Census place or town (ADDING-A-TOWN.md, step 2): BLS's area list has no "
                  f"\"{town.name} city, {state}\" or \"{town.name} town, {state}\".")

    labor = codes.get("labor")
    lb = shared(town, "labor", "state_series", "bulk_file", same_state=True)
    if labor:
        c.table("labor", f"Unemployment rate (BLS Local Area Unemployment Statistics, area {labor['area']}, "
                f"{labor['area_name']}). City rates are not seasonally adjusted; the state series is shown for context.",
                local_series=labor["local_series"], state_series=lb.get("state_series", f"LAUST{STATES[state].fips}0000000000003"),
                bulk_file=lb.get("bulk_file"))
    else:
        c.blank()
        c.fill_in(2, "[labor] local_series, from BLS's area list (download.bls.gov/pub/time.series/la/la.area).")


def config_311(c: Config, town: NewTown) -> None:
    scf = town.site.get("seeclickfix", {})
    if scf.get("places") or scf.get("linked"):
        c.blank()
        places = "; ".join(f"{p['name']}, place {p['id']} ({p['html_url']})" for p in scf.get("places", []))
        c.fill_in(1, "[seeclickfix], with the city's organization ID, once a person has confirmed the city uses it "
                  "(the issues listing needs a login now; the Open311 listing at "
                  "seeclickfix.com/open311/v2/<id>/services.json names its request types), and the 311 section and "
                  "its [freshness] sources (with 311 the tagline can say \"responds, decides, and spends\", as "
                  "Gloucester's, Malden's, and Methuen's do); or, if the city takes requests some other way, "
                  "[absences] 311 saying so. "
                  + (f"SeeClickFix's places: {places}." if places else "")
                  + (f" The city's site links {scf['linked']}." if scf.get("linked") else ""))
    else:
        c.table("absences")
        c.fill_in(1, "311, why the town has no 311 section (the system the city uses instead), as the About page "
                  "says: no SeeClickFix place is named for it.")


def config_officials(c: Config, town: NewTown, governing: str) -> None:
    c.table("officials", "Who represents you (the Officials page). Kept by hand from official city and school "
            "websites; checked is the date the list was last checked against them. Only city- and school-issued "
            "email addresses, and the mayor's office phone.")
    c.fill_in(4, "checked, the date the list below was checked against official pages.")
    c.fill_in(4, "next_election, the date of the town's next regular municipal election, from the city's election "
              "calendar or its charter.")
    if town.wards:
        if town.wards["wards"]:
            c.comment(f"The ward file is data/static/{town.wards['file']} ({town.wards['publisher']}).")
            c.set(wards_file=town.wards["file"], wards_publisher=town.wards["publisher"], wards_year=town.wards["year"],
                  wards_url=town.wards["map"])
        else:
            c.comment(f"No wards: data/static/{town.wards['file']} ({town.wards['publisher']}) has the voting "
                      "precincts, for 311.")
    else:
        c.fill_in(3, "wards_file, the town's wards (ADDING-A-TOWN.md, step 3), or none if every seat is elected "
                  "townwide.")
    for body in ("Mayor", governing, "School Committee"):
        c.blank()
        c.fill_in(4, f"the {body}, from the {town.kind}'s and the school district's own pages, confirmed against "
                  "the last election's official results (ADDING-A-TOWN.md, step 4). Never from news sites or memory.")
        c.lines += ["# [[officials.bodies]]", f"# name = {toml(body)}", '# url = ""', '# note = ""', "# members = [",
                    '#   { name = "", seat = "" },', "# ]"]


# ---- Step 6: checks ---------------------------------------------------------------------

def run_checks(town: NewTown, folder: Path, full: bool, runner=subprocess.run) -> None:
    """Build, fetch, build again, check, and list, in a copy of the folder (its data/ stays empty), and
    draw the town's share image (site/static/share/<town>.png) in the folder itself."""
    work = Path(tempfile.mkdtemp(prefix=f"new-town-{town.folder}-"))
    shutil.copytree(folder, work, dirs_exist_ok=True)
    if not full:
        (work / "config" / f"{town.slug}.toml").write_text(config_text(town, short=True).text(), encoding="utf-8")
    # The copy isn't in the network's towns/, so the layers are found by name.
    env = {**os.environ, "PUBLICK_TOWN_DIR": str(work), "TOWN": town.slug, "DOCUMENTS_LOCAL": "1",
           **({NETWORK_ENV: str(town.network.resolve())} if town.network else {}),
           "PYTHONPATH": os.pathsep.join(filter(None, [str(ENGINE_DIR), os.environ.get("PYTHONPATH")]))}
    python = sys.executable
    site = str(work / "_site")
    # Everything but the check that nothing is left to fill in: the report lists what is.
    pytest = [python, "-m", "pytest", "-p", "no:cacheprovider", "-q", str(ENGINE_DIR / "site_checks"),
              "-k", "not test_nothing_left_to_fill_in"]
    # An Archive Center's agendas are saved by fetch_minutes, so the agendas are checked after it.
    archive = tomllib.loads((work / "config" / f"{town.slug}.toml").read_text(encoding="utf-8")).get("archive", {})
    steps = [
        ("Build with no data", [python, "-m", "pipeline.build_site", "--out", site, "--no-share-cards"]),
        ("Fetch meetings" + ("" if full else " (four weeks)"), [python, "-m", "pipeline.fetch_meetings"]),
        *([("Fetch Archive Center agendas and minutes", [python, "-m", "pipeline.fetch_minutes"])]
          if archive.get("agendas_since") else []),
        ("Build with meetings", [python, "-m", "pipeline.build_site", "--out", site, "--no-share-cards"]),
        ("Site checks", pytest),
        # Fails when too few of the meetings held lately have an agenda (pipeline/launch_check.py). A check fetch
        # of four weeks often has too few meetings to tell (it says so, and passes); the first fetches check again.
        ("Agendas", [python, "-m", "pipeline.launch_check"]),
        ("Meetings shown as one", [python, "-m", "pipeline.listings"]),
        # The share image is the town's own, so it goes in its folder, not the copy.
        ("Share image", [python, "-m", "pipeline.make_share_image"]),
    ]
    for name, command in steps:
        extra = ({"PUBLICK_SITE_DIR": site, "PUBLICK_CHECK_PAGES": "sample"} if name == "Site checks"
                 else {"PUBLICK_TOWN_DIR": str(folder.resolve())} if name == "Share image" else {})
        try:
            result = runner(command, cwd=work, env={**env, **extra}, capture_output=True, text=True, timeout=3600)
            ok, output = result.returncode == 0, (result.stdout or "") + (result.stderr or "")
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, output = False, str(e)
        town.checks.append({"name": name, "ok": ok, "output": output.strip()})
        if not ok and name.startswith("Build"):
            break
    boards = Counter(m["body"] for m in json.loads((work / "data" / "meetings" / "meetings.json").read_text())
                     .values()) if (work / "data" / "meetings" / "meetings.json").exists() else Counter()
    town.site["boards"] = boards
    shutil.rmtree(work, ignore_errors=True)


# ---- The report -------------------------------------------------------------------------

def report(town: NewTown, todo: list[tuple[int, str]]) -> str:
    lines = [f"# New town: {town.name}, {town.state_name}", "",
             f"`python -m pipeline.new_town {town.name} {town.state} {town.url}`, {town.today.isoformat()}."]
    if town.stopped:
        lines += ["", f"**Stopped:** {town.stopped}"]
    lines += ["", "## What was found", "", "| Step | What | Answer | Source |", "|---|---|---|---|"]
    lines += [f"| {a.step} | {a.what} | {a.answer.replace('|', '/')} | {a.source} |" for a in town.answers]
    if town.checks:
        lines += ["", "## Checks", ""]
        lines += [f"- {c['name']}: {'passed' if c['ok'] else 'failed'}" for c in town.checks]
        boards = town.site.get("boards")
        if boards:
            lines += ["", "Boards recorded by the fetch (check each is under its usual name):", ""]
            lines += [f"- {b} ({n})" for b, n in sorted(boards.items())]
        for c in town.checks:
            if c["output"] and (not c["ok"] or c["name"] == "Meetings shown as one"):
                lines += ["", f"<details><summary>{c['name']}</summary>", "", "```", c["output"][-6000:], "```", "",
                          "</details>"]
    left = sorted(todo + town.notes, key=lambda t: t[0])
    if left:
        lines += ["", "## Left for a person", ""]
        lines += [f"{i}. Step {step}: {text}" for i, (step, text) in enumerate(left, 1)]
    return "\n".join(lines) + "\n"


# ---- Running it -------------------------------------------------------------------------

def run(town: NewTown, client, network: Path, out: Path, checks: bool = True, full: bool = False) -> int:
    """Every step for a town. Returns 0 when its folder is written, 2 when it stopped at step 1."""
    try:
        find_platform(town, client)
    except BrowserCheck as e:
        town.stopped = (f"{e} answered with a browser check, which stops automated reading. Ask the town to allow "
                        "Publick's crawler; never work around the check.")
        return 2
    except Stop as e:
        town.stopped = str(e)
        return 2
    except NetworkBlock as e:
        town.stopped = (f"{e}: the site's network refuses automated readers outright. Ask the town to allow "
                        "Publick's crawler; never work around the block.")
        return 2
    except FetchError as e:
        town.stopped = f"The city's website could not be read: {e}"
        return 2
    for step in (check_minutes, find_seeclickfix, find_school_site, find_colors):
        try:
            step(town, client)
        except BrowserCheck as e:
            town.note(1, f"{e} answered with a browser check; never work around it.")
    town.site["resets"] = client.resets
    find_codes(town, client, network)
    # Once the codes say whether it's a city or a town, for the default it offers.
    choose_governing_body(town)
    find_wards(town, client)
    closest_town(town, network)
    town.network, town.inherited = network, inherited(network, town.state)
    config = config_text(town)
    (out / "config").mkdir(parents=True)
    (out / "config" / f"{town.slug}.toml").write_text(config.text(), encoding="utf-8")
    (out / "data" / "static").mkdir(parents=True)
    if town.wards:
        (out / "data" / "static" / town.wards["file"]).write_text(town.wards["text"], encoding="utf-8")
    town.todo = config.todo
    if checks:
        run_checks(town, out, full)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("town", help='the town\'s name, as the state writes it ("Beverly")')
    parser.add_argument("state", help="its state's two-letter code")
    parser.add_argument("url", help="the city's website")
    parser.add_argument("--network", type=Path, default=Path("."), help="the network repository (default: here)")
    parser.add_argument("--out", type=Path, help="where to write the town's folder (default: towns/<town>-<state>/)")
    parser.add_argument("--report", type=Path, help="where to write the report (default: new-town-<town>-<state>.md)")
    parser.add_argument("--school-site", help="the school district's website (default: the one the homepage links)")
    parser.add_argument("--full", action="store_true", help="fetch every meeting from `since`, not four weeks")
    parser.add_argument("--no-checks", action="store_true", help="write the folder without step 6's checks")
    args = parser.parse_args()
    if args.school_site and not urlsplit(args.school_site).hostname:
        args.school_site = "https://" + args.school_site
    if args.school_site and urlsplit(args.school_site).scheme not in ("http", "https"):
        raise SystemExit(f"{args.school_site}: --school-site takes the district's web address.")
    state = args.state.upper()
    if state not in STATES:
        raise SystemExit(f"{args.state}: the helper knows the states with a package in pipeline/states/ "
                         f"({', '.join(STATES)}).")
    town = NewTown(args.town, state, args.url, ask=input if sys.stdin.isatty() else None, school_url=args.school_site)
    out = args.out or args.network / "towns" / town.folder
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} already exists: the helper starts a town, never changes one.")
    code = run(town, Client(), args.network, out, checks=not args.no_checks, full=args.full)
    path = args.report or Path(f"new-town-{town.folder}.md")
    path.write_text(report(town, town.todo), encoding="utf-8")
    print(path.read_text(encoding="utf-8"))
    print(f"Wrote {path}" + ("" if code else f" and {out}/"))
    return code


if __name__ == "__main__":
    sys.exit(main())
