"""Towns archived with no site of their own: their list, from a state's coverage state, and each one's config, from
the state's portal (Rhode Island) or the new-town helper's reading of its website.

A town is archive-only when the coverage state (pipeline/coverage_state.py) gives it no site of its own (site_town)
and at least one source a reader exists for that's being opened or is held (ARCHIVED), with neither the town nor
that source switched off. Such a town has no folder in the network: what the archive needs of it is generated.

- towns() is the state's list: each archive-only town with its slug, its Census name, kind and population, whether
  another municipality of the state has its name (namesake), its website, the sources that put it on the list and
  those switched off, the archive's since, and where its archive is kept under the documents bucket
  (PREFIX/<st>/<geoid>/, its archive/ folder beside nothing else). Towns are listed largest first. It reads nothing
  but its arguments; the sites' slugs, which no archive-only town is given, are the coverage state's site_town.
- slugs() names each municipality as the meetings server names towns (<name>-<st>, lower case, as the new-town
  helper names a site's folder): where two municipalities of a state share a name (Rutland city and Rutland town),
  each carries its kind (rutland-city-vt); where they share a name and kind too, or the name is a site's, each
  carries its geoid as well, so no one of them takes the plain name by the order of their codes.
- detect() reads the state's portal for a Rhode Island town (from_portal(), below), else the town's website with the
  new-town helper's first step (pipeline/new_town.py find_platform), and
  config_text() writes the config the archive runs from: the [site] and [town] the readers need, the meeting
  readers' tables as the helper writes them, with each board named as its source names it (the helper's own
  mapping of each name to itself) and nothing left for a person, [storage] at the town's prefix, and
  [document_archive] at the archive's since (left to the network's layer where it's the same), its listings read
  again every archive_listing.ARCHIVE_ONLY_RELIST_DAYS days (relist_days: the listing pass is what finds its new documents). The
  town's website is its own (website, from the coverage state), else the site its own sources are listed on (a town source's
  listing page on the town's own host, or an Agenda Center's). Only the readers its listed sources name are kept,
  where they name any, and a CivicPlus site's readers (CIVICPLUS) are kept together: they share a host, so a source
  names one of them whichever holds its documents. A portal the helper only guessed from the town's name (a
  CivicClerk, Legistar or PrimeGov name its homepage doesn't link) is dropped for a namesake, whose guess is as much
  the other's. A site the helper stops at (a browser check, a network block, a platform it doesn't set up), or that
  leaves no reader, gives no config: NoConfig says why. A Rhode Island town is the exception: every public body there files its meetings with
  the state's Open Meetings portal, read by the town's name (pipeline/opengov.py), so the portal alone gives its
  config (from_portal()), and its website isn't read, wherever the portal lists the town's bodies; only a town it
  lists none of is read from its website.

The config holds what the helper could read: where the helper asks a person to check something (the boards a
portal lists, a governing body it couldn't tell, committees posted under another's category), the archive takes it
as found, since it keeps every document the town lists and summarizes none. The archive run needs a data folder
too, empty but for an empty meetings store: whatever runs it makes one, as the town has no data of its own.

    python -m pipeline.archive_only towns STATE --state FILE --municipalities FILE --since DATE [--out FILE]
    python -m pipeline.archive_only config --towns FILE --geoid GEOID [--network DIR] [--out FILE]

The first prints (or writes) the state's list as JSON; the second reads the town's website and prints (or writes)
its config as TOML.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

FORMAT, VERSION = "publick-archive-towns", 1
PREFIX = "archive-only"
# The statuses (pipeline/archive_coverage.py) of a source the archive runs for: opening (its first documents are
# being checked) and held.
ARCHIVED = ("opening", "held")
# The helper's place kinds: a municipality of any other Census kind (a plantation, a village) is a town to it.
PLACE_KINDS = ("city", "town")
# The helper's readers (pipeline/new_town.py town_readers) by the reader a coverage source names: a source names the
# reader that lists it, as the site check and the rechecks record it.
READERS = {"agenda_center": "agenda_center", "civicplus_calendar": "civicplus", "civicplus": "civicplus",
           "civicclerk": "civicclerk", "legistar": "legistar", "primegov": "primegov", "proudcity": "proudcity",
           "wordpress": "wordpress", "laserfiche": "laserfiche", "revize": "revize", "revize_calendar": "revize_calendar",
           "civiclive": "civiclive", "archive": "archive", "opengov": "opengov"}
# The readers of a CivicPlus site, all on the town's own host: a source is named for its host, so it names one of them
# for whatever the site posts, in its Agenda Center, its Archive Center or on its calendar.
CIVICPLUS = {"agenda_center", "archive", "civicplus"}
# A portal the helper guesses from a town's name when its homepage links none: its site key, and how a link to it reads.
GUESSED = {"civicclerk": lambda f: f"{urlsplit(f['portal_url']).hostname}",
           "legistar": lambda f: f"{f['client']}.legistar.com",
           "primegov": lambda f: f"{f['client']}.primegov.com"}


class NoConfig(Exception):
    """The town's website gives the archive nothing to run: why, in a sentence."""


def slug_words(text: str) -> str:
    """Words as a slug: as pipeline/new_town.py's NewTown.slug writes a town's ("o-brien" for O'Brien)."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def slugs(municipalities: list[dict], taken: set[str] | frozenset = frozenset()) -> dict[str, str]:
    """{geoid: slug} for the rows (pipeline/municipalities.py's, or any with state, name, kind and geoid):
    <name>-<st>; <name>-<kind>-<st> where the state has another municipality of the name; and -<geoid> before the
    state, for every one of them, where the state has more than one of the name and kind, the slug is taken, or two
    rows would otherwise have one slug ("Foo" city and "Foo City" town)."""
    def base(row: dict) -> tuple[str, str]:
        return row["state"].lower(), slug_words(row["name"])

    names: dict[tuple[str, str], int] = {}
    kinds: dict[tuple[str, str, str], int] = {}
    for row in municipalities:
        names[base(row)] = names.get(base(row), 0) + 1
        key = (*base(row), slug_words(row.get("kind") or ""))
        kinds[key] = kinds.get(key, 0) + 1
    out = {}
    for row in municipalities:
        st, name = base(row)
        kind = slug_words(row.get("kind") or "")
        words = f"{name}-{kind}" if names[(st, name)] > 1 and kind else name
        slug = f"{words}-{st}"
        if kinds[(st, name, kind)] > 1 or slug in taken:
            slug = f"{words}-{row['geoid']}-{st}"
        out[row["geoid"]] = slug
    given: dict[str, list[str]] = {}
    for geoid, slug in out.items():
        given.setdefault(slug, []).append(geoid)
    for slug, geoids in given.items():
        if len(geoids) > 1:
            for geoid in geoids:
                out[geoid] = f"{slug[:-3]}-{geoid}{slug[-3:]}"
    return out


def archive_only(town: dict) -> bool:
    """Whether a town of a coverage state is archive-only: no site of its own, ever, not switched off, and a source
    being opened or held that isn't switched off."""
    if town.get("site_town") or town.get("had_site") or _switched_off(town):
        return False
    return any(s.get("status") in ARCHIVED and not _switched_off(s) for s in (town.get("sources") or {}).values())


def name_towns(state: dict, municipalities: list[dict], sites: set[str],
               problems: list[str] | None = None) -> None:
    """Each archive-only town of a coverage state given its slug, where it has none, in the state itself, so it's
    kept as first given from the night it's first listed; a slug a site has since taken, or another town has, is
    given again, with the town's geoid, and named in problems. sites: the network's sites' slugs."""
    towns = state.get("towns") or {}
    st = str(state.get("state") or "").lower()
    rows = [r for r in municipalities if r["state"].lower() == st]
    kept = {g: t["slug"] for g, t in towns.items() if t.get("slug") and not t.get("site_town")}
    named = slugs(rows, set(sites) | set(kept.values()))
    used: set[str] = set()
    for geoid, town in sorted(towns.items()):
        if not archive_only(town):
            continue
        slug = kept.get(geoid)
        if not slug or slug in sites or slug in used:
            slug = named.get(geoid)
            if slug is None:
                continue
            if slug in sites or slug in used or slug in kept.values():
                slug = f"{slug[:-3]}-{geoid}{slug[-3:]}" if geoid not in slug else slug
            if kept.get(geoid) and problems is not None:
                problems.append(f"{geoid}: its slug {kept[geoid]} is a site's or another town's now: {slug}")
        town["slug"] = slug
        used.add(slug)


def prefix(state: str, geoid: str) -> str:
    """The town's place in the documents bucket: its archive is <prefix>/archive/."""
    return f"{PREFIX}/{state.lower()}/{geoid}"


def _switched_off(thing: dict | None) -> bool:
    return (thing or {}).get("switch") == "off" or (thing or {}).get("status") == "switched_off"


def towns(state: dict, municipalities: list[dict], since: str, today: date | None = None) -> dict:
    """The state's archive-only towns, from its coverage state (pipeline/coverage_state.py's) and its municipalities'
    rows; since: the archive's first meeting date, for a town whose state gives none. A town's slug is the one its
    state keeps (the coverage job's, kept as first given), else slugs()'s."""
    st = str(state.get("state") or "").lower()
    rows = [r for r in municipalities if r["state"].lower() == st]
    by_geoid = {r["geoid"]: r for r in rows}
    state_towns = state.get("towns") or {}
    taken = {t["site_town"] for t in state_towns.values() if t.get("site_town")}
    named = slugs(rows, taken)
    names: dict[str, int] = {}
    for r in rows:
        names[slug_words(r["name"])] = names.get(slug_words(r["name"]), 0) + 1
    listed = []
    for geoid, town in sorted(state_towns.items()):
        row = by_geoid.get(geoid)
        if row is None or not archive_only(town):
            continue
        sources, off = [], []
        for sid, s in sorted((town.get("sources") or {}).items()):
            if _switched_off(s):
                off.append(sid)
            elif s.get("status") in ARCHIVED:
                sources.append({"id": sid, "status": s.get("status"),
                                **{k: s.get(k) for k in ("reader", "platform", "vendor", "listing_url")
                                   if s.get(k) is not None}})
        if not sources:
            continue
        listed.append({"geoid": geoid, "slug": town.get("slug") or named[geoid], "name": row["name"],
                       "kind": row.get("kind") or "",
                       "state": st.upper(), "population": int(row.get("population") or 0),
                       "namesake": names[slug_words(row["name"])] > 1,
                       "website": town.get("website"), "prefix": prefix(st, geoid),
                       "since": town.get("archive_since") or since, "sources": sources, "off": off})
    listed.sort(key=lambda t: (-t["population"], t["geoid"]))
    return {"format": FORMAT, "version": VERSION, "state": st,
            "generated_at": (today or datetime.now(timezone.utc).date()).isoformat(), "towns": listed}


def entry(listing: dict, geoid: str) -> dict:
    """One town's entry in a state's list."""
    if listing.get("format") != FORMAT or listing.get("version") != VERSION:
        raise ValueError(f"not a {FORMAT} file of version {VERSION}")
    found = next((t for t in listing.get("towns") or [] if t.get("geoid") == geoid), None)
    if found is None:
        raise KeyError(f"{geoid} isn't an archive-only town of {str(listing.get('state')).upper()}")
    return found


def website(town: dict) -> str:
    """The address the helper starts from: the town's website, else the site its own sources are listed on (a town
    source's listing page on the source's own host, or an Agenda Center's). A school's or a state portal's source
    never gives the town's website."""
    url = town.get("website") or ""
    for source in town.get("sources") or []:
        if url:
            break
        parts_of_id = str(source.get("id", "")).split("/", 2)
        scope, place = parts_of_id[0], parts_of_id[-1]
        listing = source.get("listing_url") or ""
        parts = urlsplit(listing)
        if scope != "town" or parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        if parts.hostname.lower() == place.lower() or re.match(r"/AgendaCenter\b", parts.path, re.I):
            url = f"{parts.scheme}://{parts.netloc}"
    if not url:
        raise NoConfig("no website is known for it")
    return url if re.match(r"https?://", url, re.I) else f"https://{url}"


def _keep_readers(found, town: dict) -> list[str]:
    """Drop the readers the town's listed sources don't name (where they name any; one of a CivicPlus site's names them
    all), and, for a namesake, a portal its homepage doesn't link; what was dropped, each with why."""
    site, dropped = found.site, []
    named = {READERS.get(str(s.get("reader"))) for s in town.get("sources") or [] if s.get("reader")} - {None}
    if named & CIVICPLUS:
        named |= CIVICPLUS
    home = (site.get("home") or "").lower()
    for key, link in GUESSED.items():
        if key in site and town.get("namesake") and link(site[key]).lower() not in home:
            del site[key]
            dropped.append(f"{key}: guessed from the name another municipality of the state shares")
    if named:
        # Each reader the helper keeps under its own key (a calendar is chosen within "calendars", below).
        for key in sorted(set(READERS.values()) - {"civicplus"}):
            if key in site and key not in named:
                del site[key]
                dropped.append(f"{key}: no listed source names it")
        if "civicplus" not in named:
            for calendar in site.get("calendars", []):
                if calendar.get("chosen"):
                    calendar["chosen"] = False
                    dropped.append(f"the calendar {calendar.get('name')}: no listed source names it")
    return dropped


def detect(town: dict, client, network: Path | None, today: date | None = None):
    """The town's config, with the network's layers for its state: the state's portal's alone where it gives the
    town's meetings (from_portal()), else the helper's reading of the town's website (pipeline/new_town.py NewTown,
    after find_platform); NoConfig where the helper stops or finds no meeting reader."""
    from pipeline import new_town as nt

    if town["state"] not in nt.STATES:
        raise NoConfig(f"the helper doesn't know {town['state']}: it has no package in pipeline/states/")
    today = today or datetime.now(timezone.utc).date()
    found = from_portal(town, client, today)
    if found is not None:
        found.note(1, "Its meetings are read from the state's portal alone, where its public bodies file them; "
                      "its website isn't read.")
    else:
        found = from_website(town, client, today)
    if network is not None:
        found.network, found.inherited = network, nt.inherited(network, found.state)
    return found


# new_town.find_opengov's note for a town the portal lists no meetings of: the only outcome that leaves its website.
PORTAL_LISTS_NONE = "The Open Meetings portal lists no meetings"


def from_portal(town: dict, client, today: date):
    """A Rhode Island town's meetings from the state's Open Meetings portal alone, by its name, as the helper finds
    them on a town's website (new_town.find_opengov): None for a town of another state, or one the portal lists no
    body of; NoConfig where the portal couldn't be read (its website isn't read in its place)."""
    from pipeline import new_town as nt
    from pipeline import opengov

    if town["state"] != "RI":
        return None
    try:
        url = website(town)
    except NoConfig:
        url = opengov.DASHBOARD
    found = nt.NewTown(town["name"], town["state"], url, today=today)
    found.codes["kind"] = town["kind"] if town.get("kind") in PLACE_KINDS else "town"
    found.governing = None
    # No website of its own read: the portal is the meetings' only address.
    found.site.update(base_url=opengov.BASE, home="", platforms=[])
    before = len(found.notes)
    nt.find_opengov(found, client)
    if "opengov" in found.site:
        return found
    said = [note for _, note in found.notes[before:]]
    if any(note.startswith(PORTAL_LISTS_NONE) for note in said):
        return None
    raise NoConfig(f"the state's portal couldn't be read: {'; '.join(said) or 'no reason given'}")


def from_website(town: dict, client, today: date):
    """The helper's reading of the town's website alone: NoConfig where it stops or finds no reader its listed
    sources name."""
    from pipeline import new_town as nt
    from pipeline.http import FetchError, NetworkBlock

    found = nt.NewTown(town["name"], town["state"], website(town), today=today)
    found.codes["kind"] = town["kind"] if town.get("kind") in PLACE_KINDS else "town"
    found.governing = None
    try:
        nt.find_platform(found, client)
    except nt.BrowserCheck as e:
        raise NoConfig(f"{e} answered with a browser check") from e
    except NetworkBlock as e:
        raise NoConfig(f"{e}: the site's network refuses automated readers") from e
    except nt.Stop as e:
        raise NoConfig(str(e)) from e
    except FetchError as e:
        raise NoConfig(f"its website couldn't be read: {e}") from e
    found.site["resets"] = getattr(client, "resets", 0)
    if not nt.town_readers(found):
        raise NoConfig("the helper found no meeting reader on its website")
    dropped = _keep_readers(found, town)
    if not nt.town_readers(found):
        raise NoConfig("no reader the helper found is one its listed sources name: " + "; ".join(dropped))
    return found


def config_text(town: dict, found) -> str:
    """The town's config, for the archive: found is detect()'s. The helper's lines for a person ("To fill in") are
    left out, and each board is named as its source names it."""
    from pipeline import new_town as nt
    from pipeline.archive_listing import ARCHIVE_ONLY_RELIST_DAYS
    from pipeline.states import USER_AGENT

    c = nt.Config(found.inherited)
    c.comment(f"The document archive's config for {town['name']}, {found.state_name} (geoid {town['geoid']}): a town "
              "with no site, written by python -m pipeline.archive_only from the state's portal or the helper's reading of its website.")
    site = found.inherited.get("site", {})
    c.table("site", name=f"{town['name']} archive", timezone=site.get("timezone", "America/New_York"),
            user_agent=USER_AGENT)
    c.table("town", name=town["name"], state=found.state_name, state_abbr=found.state,
            official_site=found.url.rstrip("/"))
    since = date.fromisoformat(town["since"])
    governing = nt.governing_body(found) or nt.default_governing_body(found)
    nt.config_meetings(c, found, governing, since, short=False, past_agendas=False, both_centers=True)
    c.table("storage", prefix=town["prefix"])
    # Its listings read again daily: with no daily run, the listing pass is what finds its new documents.
    c.table("document_archive", since=town["since"], relist_days=ARCHIVE_ONLY_RELIST_DAYS)
    return "\n".join(_without_fill_ins(c.lines)) + "\n"


def _without_fill_ins(lines: list[str]):
    """The config's lines but the helper's comments for a person: "# To fill in: ..." and the lines indented under it."""
    from pipeline.new_town import FILL_IN
    skipping = False
    for line in lines:
        if line.startswith(f"# {FILL_IN}"):
            skipping = True
            continue
        if skipping and line.startswith("#   "):
            continue
        skipping = False
        yield line


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    t = sub.add_parser("towns", help="the state's archive-only towns, as JSON")
    t.add_argument("state_code", metavar="STATE")
    t.add_argument("--state", required=True, type=Path, help="the state's coverage state (state/<st>.json)")
    t.add_argument("--municipalities", required=True, type=Path)
    t.add_argument("--since", required=True, help="the archive's first meeting date, for a town with none")
    t.add_argument("--out", type=Path)
    c = sub.add_parser("config", help="one town's config, as TOML, from its website")
    c.add_argument("--towns", required=True, type=Path, help="the state's list (the towns command's)")
    c.add_argument("--geoid", required=True)
    c.add_argument("--network", type=Path, help="the network's repository, for its defaults/ layers")
    c.add_argument("--out", type=Path)
    a = p.parse_args(argv)

    if a.command == "towns":
        state = json.loads(a.state.read_text())
        if str(state.get("state", "")).lower() != a.state_code.lower():
            p.error(f"{a.state} is {state.get('state')!r}'s state, not {a.state_code}'s")
        listing = towns(state, _read_csv(a.municipalities), a.since)
        text = json.dumps(listing, indent=1, sort_keys=True) + "\n"
    else:
        from pipeline import new_town as nt
        try:
            town = entry(json.loads(a.towns.read_text()), a.geoid)
        except (KeyError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        try:
            text = config_text(town, detect(town, nt.Client(), a.network))
        except NoConfig as e:
            print(f"no config: {e}", file=sys.stderr)
            return 3
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
