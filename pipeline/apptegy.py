"""Apptegy, the platform of many school districts' websites: what its pages hold that a page of links doesn't show.

The generic reader of a page of meeting links (pipeline/linkpage.py) reads an Apptegy page as any other;
what's here is only what the platform does its own way, read the same for every district on it:

- A page's content as its script holds it (window.clientWorkStateTemp = JSON.parse("...")): its layout
  rows, columns and content (structure()), and the columns a heading names (columns()): Biddeford
  Schools' "Agendas and Minutes" page, a column a board's ([page_meetings] columns, read by
  column_meetings() and checked by check_columns()).
- A document folder (/documents/.../<folder id>), whose files are listed only in the page's Nuxt payload
  (__NUXT_DATA__), not as links (folder()): Manchester School District's. Its agendas and minutes are
  read as a list of links (folder_links()), and a folder of years from `since` on (year_folders()): a
  calendar year's ("2026", Manchester's) or a school year's ("2026-2027", Sutton Public Schools'). A
  folder named for what it holds ("Agendas", "Minutes": its name, folder_name(), says one kind,
  folder_kind()) gives that kind to a file named by its date alone (Sutton's "November 9, 2026"), and a
  year's folders of that kind are read with it (kind_folders(): Sutton's "2026-2027" holds "Agendas" and
  "Minutes" folders, beside its subcommittees' and its packets', which aren't read).
- A short link (aptg.co/..., SHORT_LINK), which South Burlington School District links about half its
  agendas and minutes by: followed to the file it leads to, once (ShortLinks).

A page whose content is HTML escaped inside a script's JSON (Worcester Public Schools') is read back by
linkpage.readable(), since any site can do that.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urljoin

from pipeline import dates, finalsite
from pipeline.http import FetchError
from pipeline.meeting_names import words

# A link that redirects to the document it names: an Apptegy short link ("https://aptg.co/Lj5CdR"), followed
# by ShortLinks.
SHORT_LINK = re.compile(r"^https?://(?:www\.)?aptg\.co/\w+/?$", re.I)


# An Apptegy page's content, as its script holds it: window.clientWorkStateTemp = JSON.parse("...").
STATE = re.compile(r'JSON\.parse\("((?:[^"\\]|\\.)*)"\)')


def structure(page: str) -> dict | None:
    """The tree of an Apptegy page's content (page.content.structure in the JSON its script parses):
    nodes of layout rows (LAYOUT_NODE_*), their columns (BASE_COLUMN), and content (CONTENT_NODE_*,
    with its HTML in content.html). None for a page that isn't one."""
    for found in STATE.finditer(page):
        try:
            state = json.loads(json.loads(f'"{found.group(1)}"'))
        except (ValueError, RecursionError):
            continue
        # Another script's JSON, laid out otherwise ({"page": "home"}), is passed over for the next one.
        page_state = state.get("page") if isinstance(state, dict) else None
        content = page_state.get("content") if isinstance(page_state, dict) else None
        tree = content.get("structure") if isinstance(content, dict) else None
        if isinstance(tree, dict):
            return tree
    return None


# An accordion's panel: its title is in its properties ({"text": "December 10, 2026"}), not in its content's HTML.
PANEL = "CONTENT_NODE_PANEL"


def panel_title(node: dict) -> str:
    """An accordion panel's own title ("December 10, 2026", "2025-2026"), or "" for any other node."""
    properties = node.get("properties")
    title = properties.get("text") if node.get("type") == PANEL and isinstance(properties, dict) else None
    return " ".join(title.split()) if isinstance(title, str) else ""


def node_html(node: dict) -> str:
    """A node's HTML: its own content's and its children's, in order. An accordion panel's title comes first, as a
    heading of its own, as the page shows it above the panel's content: a reader takes a dated title as the line
    its links are under (Andover Public Schools' "December 10, 2026", each panel a meeting's)."""
    content = node.get("content")
    own = content.get("html", "") if isinstance(content, dict) and isinstance(content.get("html"), str) else ""
    title = panel_title(node)
    heading = f"<h4>{html.escape(title)}</h4>" if title else ""
    return heading + own + "".join(node_html(child) for child in node.get("nodes") or [] if isinstance(child, dict))


def has_dated_panels(tree: dict | None) -> bool:
    """Whether a page's content (structure()) has an accordion panel titled with a date ("December 10, 2026"): a
    panel a meeting's. A panel titled otherwise ("Meeting Schedule", "FAQ") isn't."""
    if not isinstance(tree, dict):
        return False
    return (bool(dates.find_dates(panel_title(tree), short_dashed_years=False))
            or any(has_dated_panels(child) for child in tree.get("nodes") or [] if isinstance(child, dict)))


def content_html(page: str) -> str | None:
    """An Apptegy page's content as HTML, from its script (structure()), with each accordion panel's title as a heading
    above its content (node_html()), for a page whose panels are its meetings (has_dated_panels()): the HTML a page
    draws holds a panel's title only in its script's JSON, where no line of text has it. None for any other page,
    which is read as it is drawn."""
    tree = structure(page)
    return node_html(tree) if has_dated_panels(tree) else None


def columns(page: str) -> dict[str, str]:
    """An Apptegy page's columns that a heading names, as {heading: the column's HTML}. A column's
    heading is its first node, a heading; or, for a column of a row just under a row of as many
    columns each holding only a heading, the heading above it (Biddeford's: a row of four headings,
    then a row of four accordions)."""
    found = structure(page)
    found_columns: dict[str, str] = {}

    def heading(node: dict) -> str | None:
        return finalsite.text(node_html(node)) or None if node.get("type") == "CONTENT_NODE_HEADING" else None

    def walk(node: dict) -> None:
        above: list[str] | None = None
        for child in node.get("nodes") or []:
            if not isinstance(child, dict):
                continue
            cells = [c for c in child.get("nodes") or [] if isinstance(c, dict) and c.get("type") == "BASE_COLUMN"]
            if not str(child.get("type", "")).startswith("LAYOUT_NODE") or not cells:
                above = None
                walk(child)
                continue
            contents = [[n for n in c.get("nodes") or [] if isinstance(n, dict)] for c in cells]
            names = [heading(nodes[0]) if nodes else None for nodes in contents]
            if all(len(nodes) == 1 and name for nodes, name in zip(contents, names, strict=True)):
                above = names
                continue
            for i, nodes in enumerate(contents):
                name = names[i] if nodes and names[i] else above[i] if above and len(above) == len(cells) else None
                rest = nodes[1:] if nodes and names[i] else nodes
                if name:
                    found_columns[name] = "".join(node_html(n) for n in rest)
            above = None
            for nodes in contents:
                for n in nodes:
                    walk(n)

    if found:
        walk(found)
    return found_columns


def column_meetings(page: str, boards: dict[str, str], read) -> tuple[list[dict], list[str]]:
    """The meetings of a page whose columns are each a board's ([page_meetings] columns, a column's
    heading -> its board): each column named in boards is read as a page of that board's meetings by
    read(the column's HTML, its board), which gives (meetings, entries not read) as
    pipeline/linkpage.meetings() does. Headings are matched by their words, and one not on the page is
    reported with the entries not read."""
    on_page = {words(name): column for name, column in columns(page).items()}
    found, unrecognized = [], []
    for name, board in boards.items():
        if words(name) not in on_page:
            unrecognized.append(f"(no column headed {name!r})")
            continue
        in_column, not_read = read(on_page[words(name)], board)
        found += in_column
        unrecognized += not_read
    return found, unrecognized


def check_columns(settings: dict, where: str) -> None:
    """[page_meetings] columns, checked as the town's config is loaded."""
    boards = settings.get("columns", {})
    if not isinstance(boards, dict) or not all(isinstance(k, str) and k and isinstance(v, str) and v
                                               for k, v in boards.items()):
        raise SystemExit(f'{where}: columns must map a column\'s heading on the page to its board, like '
                         '"Advisory Committee on Policy" = "School Committee Policy Committee".')


# A Nuxt site's state, as the page carries it: a JSON array whose containers hold the indexes of their values.
NUXT_DATA = re.compile(r'<script\b[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S | re.I)
# The wrappers Nuxt puts around a value ("Reactive", index): the value is the index's.
NUXT_WRAPPERS = {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}


def folder_state(page: str) -> list[dict] | None:
    """What an Apptegy document folder's page's Nuxt payload says of it: its data["document-folder-id-<id>"]
    ({"foldersAndDocuments", "folderBreadcrumbs"}). None for a page that isn't one."""
    found = NUXT_DATA.search(page)
    if not found:
        return None
    try:
        data = json.loads(found.group(1))
    except ValueError:
        return None
    if not isinstance(data, list) or not data:
        return None

    def value(i, depth: int = 0):
        # An index into the payload, read back into what it stands for; a negative one is undefined or null.
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(data) or depth > 12:
            return None
        v = data[i]
        if isinstance(v, list):
            if len(v) == 2 and v[0] in NUXT_WRAPPERS:
                return value(v[1], depth + 1)
            return [value(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: value(x, depth + 1) for k, x in v.items()}
        return v

    # The payload's first entry is its root, inside a wrapper ("ShallowReactive", index): read only its "data".
    root, depth = data[0], 0
    while isinstance(root, list) and len(root) == 2 and root[0] in NUXT_WRAPPERS and depth < 5:
        root, depth = data[root[1]] if isinstance(root[1], int) and 0 <= root[1] < len(data) else None, depth + 1
    state = value(root["data"], 1) if isinstance(root, dict) and "data" in root else None
    if not isinstance(state, dict):
        return None
    folders = [f for key, f in state.items() if key.startswith("document-folder-id-") and isinstance(f, dict)]
    return folders or None


def folder(page: str) -> list[dict] | None:
    """An Apptegy document folder's items, as its page's Nuxt payload has them
    (data["document-folder-id-<id>"].foldersAndDocuments): its files ({"file_name", "url", "position"})
    and its folders ({"folder_name", "url", "isFolder"}). None for a page that isn't one."""
    folders = folder_state(page)
    if folders is None:
        return None
    return [item for f in folders for item in f.get("foldersAndDocuments") or [] if isinstance(item, dict)]


def folder_name(page: str) -> str:
    """An Apptegy document folder's own name, the last of its breadcrumbs ("Resources", "School Committee",
    "2026-2027", "Agendas"); "" for a page that isn't one, or doesn't say."""
    for f in folder_state(page) or []:
        crumbs = [c for c in f.get("folderBreadcrumbs") or [] if isinstance(c, dict)]
        if crumbs and isinstance(crumbs[-1].get("name"), str):
            return crumbs[-1]["name"].strip()
    return ""


FOLDER_MINUTES = re.compile(r"\bminutes\b", re.I)
FOLDER_AGENDAS = re.compile(r"\bagendas?\b", re.I)


def folder_kind(name: str) -> str | None:
    """The kind of document a folder holds, by its name: "agenda" ("Agendas", "2026 Agendas"), "minutes"
    ("Minutes"), or None, for a folder that names both ("Agenda, Minutes & School Committee Packets") or
    neither."""
    minutes, agendas = bool(FOLDER_MINUTES.search(name or "")), bool(FOLDER_AGENDAS.search(name or ""))
    return None if minutes == agendas else "minutes" if minutes else "agenda"


# A folder named for a kind of document and nothing else, but a year: "Agendas", "Minutes", "2026 Agendas".
KIND_FOLDER_NAME = re.compile(r"\W*(?:(?:19|20)\d\d\W*)?(?:agendas?|minutes)\W*(?:(?:19|20)\d\d\W*)?", re.I)


def kind_folders(page: str, page_url: str) -> list[str]:
    """An Apptegy document folder's folders named for a kind of document and nothing else ("Agendas",
    "Minutes"), in the order listed: inside a school year's folder, its board's agendas and minutes. A
    folder that names anything more ("Policy Subcommittee Minutes") is another board's, and isn't read."""
    return [urljoin(page_url, str(item["url"])) for item in sorted(folder(page) or [], key=position)
            if item.get("url") and KIND_FOLDER_NAME.fullmatch(str(item.get("folder_name") or ""))]


# Words a file named by its date can add that say which version it is, not what it is.
VERSION_WORDS = {"revised", "amended", "updated", "corrected", "special", "regular", "meeting", "emergency"}


def named_by_date(name: str) -> bool:
    """Whether a file's name is its meeting's date, alone ("November 9, 2026") or with words that say which
    version or meeting it is ("November 9, 2026 - Revised", "November 9, 2026 Special Meeting", "November 9,
    2026 (2)"): a name that says nothing of what the file is."""
    if len(dates.find_dates(name)) != 1:
        return False
    rest = re.findall(r"[^\W_]+", dates.without_dates(name).lower())
    return all(word in VERSION_WORDS or word.isdigit() and len(word) <= 2 for word in rest)


def position(item: dict) -> int:
    try:
        return int(item.get("position") or 0)
    except (TypeError, ValueError):
        return 0


# How a file named by its date alone is labelled, in a folder of one kind (folder_kind).
KIND_LABELS = {"agenda": "Agenda", "minutes": "Minutes"}


# A file that replaces another of its meeting's: "2026-10-26 BOSC Agenda - Revised", "November 9, 2026 - Amended".
REVISED = re.compile(r"\b(?:revised|amended|updated|corrected)\b", re.I)


def newest_first(dated: list[tuple[int, str]]) -> bool:
    """Whether a folder lists its files newest first, from its files' (position, date): Sutton Public Schools'
    folders do, Manchester School District's list them oldest first. Read from the dates, not assumed: the
    direction most pairs of differently dated files run in, oldest first where they don't say."""
    ordered = sorted(dated)
    later = earlier = 0
    for i, (_, first) in enumerate(ordered):
        for _, second in ordered[i + 1:]:
            later += second > first
            earlier += second < first
    return earlier > later


def folder_links(items: list[dict], wanted, kind: str | None = None) -> str:
    """A folder's files that wanted(label) keeps (a reader's agendas and minutes) as a list of links,
    labelled with their names, newest meeting first. Of a meeting's files (the same date), a revised or
    amended one comes first, then the newer: the one the folder lists after the other where it lists
    oldest first, before it where it lists newest first (newest_first()), so a reader taking the first
    of each kind takes the meeting's latest whatever order the folder keeps. In a folder of one kind of
    document (kind, folder_kind()), a file named by its date (named_by_date(): "November 9, 2026",
    "November 9, 2026 - Revised") is labelled with that kind too ("November 9, 2026 Agenda"); a file
    whose name says anything else is read by its name. Its other files (memos, handouts) are left out."""
    def label(item: dict) -> str:
        name = str(item["file_name"])
        return f"{name} {KIND_LABELS[kind]}" if kind in KIND_LABELS and named_by_date(name) else name

    files = [(item, label(item)) for item in items if item.get("file_name") and item.get("url")]
    days = {id(item): day.isoformat() if (day := dates.find_date(name)) else "" for item, name in files}
    newer = -1 if newest_first([(position(item), days[id(item)]) for item, _ in files if days[id(item)]]) else 1
    files.sort(key=lambda f: (days[id(f[0])], bool(REVISED.search(f[1])), newer * position(f[0])), reverse=True)
    return "<ul>" + "".join(f'<li><a href="{html.escape(str(f["url"]))}">{html.escape(name)}</a></li>'
                            for f, name in files if wanted(name)) + "</ul>"


# A year or a school year in a folder's name ("2026", "2026-2027", "2025-26").
YEAR = r"(?<!\d)(?:19|20)\d\d(?:\s*[-\u2013\u2014/]\s*(?:\d{4}|\d{2}))?(?!\d)"
YEAR_IN_NAME = re.compile(YEAR)
# A folder of years' name: a year or a school year, alone ("2026", "2026-2027", "2025-26") or with words that say no
# more than which year and what it holds ("SC Minutes SY: 2025-2026", "School Year 2025-2026", "2026 Agendas").
YEAR_NAME = re.compile(rf"[^\d]*{YEAR}[^\d]*")
# Words a folder of years' name can't have: another kind of body's (a "Policy Subcommittee 2025-2026" folder in a
# board's folder is the subcommittee's), or an archive's of many years ("SC Minutes Archive: 2009-2020").
NOT_A_YEAR = re.compile(r"\b(?:sub-?\s*committees?|committees?|boards?|commissions?|councils?|task\s+force|"
                        r"working\s+groups?|teams?|archives?)\b", re.I)


def year_name(name: str) -> bool:
    """Whether a folder's name names one year, the year of a board's folder of years: a calendar year ("2026"), a
    school year ("2025-2026", "2025-26"), alone or with words that name no body and no archive ("SC Minutes SY:
    2025-2026", "2026 Agendas"). An abbreviation ("SC") is a board's own folder's way of naming it, not another
    body's. A run of years ("2009-2020") is an archive's, not one school year's."""
    found = YEAR_IN_NAME.findall(name or "")
    if len(found) != 1 or not YEAR_NAME.fullmatch(name):
        return False
    years = [int(y) for y in re.findall(r"\d+", found[0])]
    if len(years) == 2 and (years[1] if years[1] >= 100 else years[0] // 100 * 100 + years[1]) - years[0] not in (0, 1):
        return False
    return not NOT_A_YEAR.search(YEAR_IN_NAME.sub(" ", name))


def year_folders(page: str, page_url: str, since: str) -> list[str]:
    """An Apptegy document folder's folders named by a year, from since's on, newest first: a board's folder
    of years, each year's files in a folder of its own. A year is a calendar year ("2025", "2026") or a school
    year ("2025-2026", kept while it ends in since's year or later: dates.folder_year), alone in the folder's
    name or with words around it (year_name(): Andover Public Schools' "SC Minutes SY: 2025-2026")."""
    items = folder(page) or []
    years = [(year, item["url"]) for item in items
             if item.get("url") and year_name(name := str(item.get("folder_name") or ""))
             and (year := dates.folder_year(name)) and year >= int(str(since)[:4])]
    return [urljoin(page_url, str(url)) for _, url in sorted(set(years), reverse=True)]


class ShortLinks:
    """Where short links lead, each asked once: a short link leads to the same file for good. known is what
    earlier runs found ({short link: file}); used, what this run's pages link, for the caller to keep."""

    def __init__(self, client, known: dict, errors: list[str]):
        self.client, self.known, self.errors, self.used = client, known, errors, {}

    def resolve(self, url: str) -> str | None:
        """The file a short link leads to, followed with HEAD requests; None, and an error, for one that
        doesn't lead to a file."""
        if url not in self.known:
            target = url
            try:
                for _ in range(3):   # a short link to another short link, at most
                    target = self.client.location(target) or target
                    if not SHORT_LINK.match(target):
                        break
            except FetchError as e:
                self.errors.append(f"{url}: {e}")
                return None
            if target == url or SHORT_LINK.match(target):
                self.errors.append(f"{url}: doesn't lead to a file")
                return None
            self.known[url] = target
        self.used[url] = self.known[url]
        return self.known[url]
