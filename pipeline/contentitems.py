"""The content service behind a SharpSchool or CivicLive website's document libraries.

SharpSchool (a school district's website) and CivicLive (a city's) are one platform underneath: an ASP.NET
site whose pages draw each document library with the same script, ContentItemListUI, and fill it from the
same service, /portal/svc/ContentItemSvc.asmx/GetItemList. The page writes the library's top folder's id and
its settings into the script:

    new ContentItemListUI('<folder id>', null, '[]', {<settings>}, selectMultiSwitch...)

and the script posts {"parentId": <a folder's id>, "Params": <the settings, as the page wrote them>} for a
folder's items. Without the settings the service refuses (HTTP 500). Its answer is {"d": {"DataObject":
[<item>, ...]}}: each item has its name (Name, and Title, typed by whoever filed it), its type (Type:
"content_folder" for a folder), its id (ItemId), a file's extension (Extension), when it was filed and last
changed (CreationDate, ModifiedDate: "/Date(1791577344000)/", in milliseconds), and a file's download link
(DownloadLink: /common/pages/GetFile.ashx?key=...).

Springfield Public Schools' minutes (pipeline/sharpschool.py) and Lynn's boards' agendas and minutes
(pipeline/civiclive.py) are read with it.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

SERVICE = "/portal/svc/ContentItemSvc.asmx/GetItemList"

# The library's script on the page: its folder's id and its settings.
LIBRARY = re.compile(r"new ContentItemListUI\('(\d+)',\s*null,\s*'\[\]',\s*(\{.*?\}),\s*selectMultiSwitch", re.S)
DATE = re.compile(r"/Date\((-?\d+)\)/")
YEAR = re.compile(r"\b(20\d{2})\b")


def library(page: str) -> tuple[str, str] | None:
    """The library's folder id and its settings (the JSON the service is posted), from its page."""
    found = LIBRARY.search(page)
    return (found.group(1), found.group(2)) if found else None


def service_url(page_url: str) -> str:
    return urljoin(page_url, SERVICE)


def request_body(folder: str, settings: str) -> dict:
    return {"parentId": folder, "Params": settings}


def items(answer: dict) -> list[dict]:
    """A folder's items from the service's answer: {"d": {"DataObject": [...]}}. ValueError for an answer that isn't
    one ({"d": null}, an error's page read as JSON, an item that isn't an object): a reader takes it for a folder it
    couldn't read, never for an empty one, which would take its files off their meetings."""
    inner = answer.get("d") if isinstance(answer, dict) else None
    found = inner.get("DataObject") if isinstance(inner, dict) else None
    if not isinstance(found, list) or not all(isinstance(i, dict) for i in found):
        raise ValueError("not a folder's items")
    return found


def is_folder(item: dict) -> bool:
    return item.get("Type") == "content_folder"


def folder_years(item: dict) -> list[int]:
    """The years a folder's name gives: "2026 Meetings" -> [2026], "2025-2026" -> [2025, 2026]."""
    return [int(y) for y in YEAR.findall(str(item.get("Name") or ""))]


def year_folders(found: list[dict], since: str) -> list[dict]:
    """The folders of years from `since` on: "2026 Meeting Minutes", or "2025-2026" for a school year."""
    first = int(since[:4])
    return [f for f in found if is_folder(f) and any(y >= first for y in folder_years(f))]


def when(value, timezone_name: str) -> str:
    """One of the service's times ("/Date(1791577344000)/"), in the town's time: '2026-10-09T13:02'; '' if it
    isn't one."""
    found = DATE.search(str(value or ""))
    if not found:
        return ""
    moment = datetime.fromtimestamp(int(found.group(1)) / 1000, timezone.utc).astimezone(ZoneInfo(timezone_name))
    return moment.strftime("%Y-%m-%dT%H:%M")


def changed(item: dict, timezone_name: str) -> str:
    """When the file was last changed, in the town's time: '2026-10-09T13:02'; '' if not given."""
    return when(item.get("ModifiedDate"), timezone_name)


def created(item: dict, timezone_name: str) -> str:
    """When the file was filed, in the town's time: '2026-10-09T13:02'; '' if not given."""
    return when(item.get("CreationDate"), timezone_name)
